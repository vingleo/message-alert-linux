#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CRAC 业余无线电台操作技术能力验证（B类）开考城市自动监测与提醒工具 (CentOS 7.9 / Linux 版)

兼容环境：CentOS 7.9 + Python 3.6+（yum install -y python3 即可），零第三方依赖。
数据源：https://zhipu.allspectrum.cn:9528/CRAC/crac/pages/list_examMsg.html
底层接口：POST https://zhipu.allspectrum.cn:9528/CRAC/app/exam_advice/examAdviceList
"""

import argparse
import base64
import html
import json
import logging
import os
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path
from typing import Any, Dict, List


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"


def safe_print(text: str) -> None:
    """兼容 CentOS 7.9 cron 环境下 LANG=C 导致的中文输出 UnicodeEncodeError"""
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((text + "\n").encode("utf-8", errors="replace"))
        sys.stdout.buffer.flush()


class SafeStreamHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            super().emit(record)
        except UnicodeEncodeError:
            msg = self.format(record) + self.terminator
            self.stream.buffer.write(msg.encode("utf-8", errors="replace"))
            self.flush()


def setup_logger(log_path: Path) -> logging.Logger:
    logger = logging.getLogger("crac_monitor")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    ch = SafeStreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    fh = logging.FileHandler(str(log_path), encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    return logger


def load_config(config_path: Path) -> Dict[str, Any]:
    if not config_path.exists():
        raise FileNotFoundError(
            "配置文件不存在: {}。请先复制 config.example.json 为 config.json 并填写配置。".format(
                config_path
            )
        )
    with open(str(config_path), "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_path(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else BASE_DIR / path


def load_state(state_path: Path) -> Dict[str, Any]:
    if not state_path.exists():
        return {"seen_ids": {}, "last_check": None}
    try:
        with open(str(state_path), "r", encoding="utf-8") as f:
            data = json.load(f)
            if "seen_ids" not in data or not isinstance(data["seen_ids"], dict):
                data["seen_ids"] = {}
            return data
    except Exception:
        return {"seen_ids": {}, "last_check": None}


def save_state(state_path: Path, state: Dict[str, Any]) -> None:
    tmp_path = state_path.with_suffix(".tmp")
    with open(str(tmp_path), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(str(tmp_path), str(state_path))


def build_detail_url(detail_page_url: str, advice_id: str) -> str:
    enc_id = base64.b64encode(advice_id.encode("utf-8")).decode("ascii")
    enc_type = base64.b64encode(b"0").decode("ascii")
    return "{}?id={}&type={}".format(detail_page_url, enc_id, enc_type)


def fetch_exam_page(
    api_cfg: Dict[str, Any], page_no: int, page_size: int
) -> List[Dict[str, Any]]:
    payload = json.dumps(
        {
            "req": {
                "type": "0",
                "page_no": str(page_no),
                "page_size": str(page_size),
            }
        }
    ).encode("utf-8")

    headers = {
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Referer": api_cfg.get(
            "list_page_url",
            "https://zhipu.allspectrum.cn:9528/CRAC/crac/pages/list_examMsg.html",
        ),
    }

    req = urllib.request.Request(
        api_cfg["url"], data=payload, headers=headers, method="POST"
    )

    ctx = None
    if not api_cfg.get("verify_ssl", False):
        ctx = ssl._create_unverified_context()

    timeout = api_cfg.get("timeout_seconds", 20)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read().decode("utf-8", errors="replace")

    data = json.loads(raw)
    if data.get("code") != 10000:
        raise RuntimeError(
            "接口返回异常: code={}, msg={}".format(data.get("code"), data.get("msg"))
        )
    return data.get("res", {}).get("list", []) or []


def normalize_item(item: Dict[str, Any], api_cfg: Dict[str, Any]) -> Dict[str, Any]:
    exam = item.get("exam") or {}
    advice_id = str(item.get("adviceId") or item.get("id") or "")
    exam_type = str(item.get("examType") or exam.get("type") or "").strip().upper()
    exam_state = item.get("examState")
    try:
        exam_state_int = int(exam_state) if exam_state not in (None, "") else -1
    except ValueError:
        exam_state_int = -1

    detail_url = (
        build_detail_url(api_cfg["detail_page_url"], advice_id)
        if advice_id and api_cfg.get("detail_page_url")
        else api_cfg.get("list_page_url", "")
    )

    return {
        "advice_id": advice_id,
        "name": str(item.get("name") or "").strip(),
        "exam_type": exam_type,
        "exam_state": exam_state_int,
        "is_expired": exam_state_int > 1,
        "create_date": str(item.get("createDate") or "").strip(),
        "organizer": str(exam.get("organizer") or "").strip(),
        "exam_area": str(exam.get("examArea") or "").strip(),
        "exam_date": str(exam.get("examDate") or "").strip(),
        "signup_start": str(exam.get("signUpStartDate") or "").strip(),
        "signup_end": str(exam.get("signUpEndDate") or "").strip(),
        "supplement_end": str(exam.get("supplementEndDate") or "").strip(),
        "max_num": exam.get("maxNum", ""),
        "telephone": str(exam.get("telephone") or "").strip(),
        "email": str(exam.get("email") or "").strip(),
        "detail_url": detail_url,
    }


def match_filter(record: Dict[str, Any], filter_cfg: Dict[str, Any]) -> bool:
    target_types = [t.strip().upper() for t in filter_cfg.get("exam_types", ["B"])]
    if target_types and record["exam_type"] not in target_types:
        return False

    if filter_cfg.get("only_active", True) and record["is_expired"]:
        return False

    keywords = [k.strip() for k in filter_cfg.get("city_keywords", []) if k.strip()]
    if keywords:
        haystack = " ".join(
            [record["name"], record["organizer"], record["exam_area"]]
        )
        if not any(kw in haystack for kw in keywords):
            return False

    return True


def fetch_matching_exams(
    cfg: Dict[str, Any], logger: logging.Logger
) -> List[Dict[str, Any]]:
    api_cfg = cfg["api"]
    filter_cfg = cfg["filter"]
    pages = int(api_cfg.get("pages_to_check", 3))
    page_size = int(api_cfg.get("page_size", 20))

    seen_in_run = set()
    matched = []  # type: List[Dict[str, Any]]

    for page_no in range(1, pages + 1):
        items = fetch_exam_page(api_cfg, page_no, page_size)
        logger.info("抓取第 %d 页成功，共 %d 条公告", page_no, len(items))
        if not items:
            break
        for raw_item in items:
            rec = normalize_item(raw_item, api_cfg)
            if not rec["advice_id"] or rec["advice_id"] in seen_in_run:
                continue
            seen_in_run.add(rec["advice_id"])
            if match_filter(rec, filter_cfg):
                matched.append(rec)

    return matched


def format_plain_text(records: List[Dict[str, Any]], list_page_url: str) -> str:
    lines = [
        "监测到 {} 条新的 CRAC 业余无线电考试公告：".format(len(records)),
        "官网列表页：{}".format(list_page_url),
        "=" * 60,
    ]
    for idx, r in enumerate(records, 1):
        status = "已过期" if r["is_expired"] else "可关注/报名中"
        lines.extend(
            [
                "[{}] {}".format(idx, r["name"]),
                "    考试类别: {} 类 | 状态: {}".format(r["exam_type"], status),
                "    发布时间: {}".format(r["create_date"]),
                "    组织单位: {}".format(r["organizer"] or "-"),
                "    考试地点: {}".format(r["exam_area"] or "-"),
                "    报名时间: {} 至 {}".format(
                    r["signup_start"] or "-", r["signup_end"] or "-"
                ),
                "    考试时间: {} | 名额上限: {}".format(
                    r["exam_date"] or "-", r["max_num"]
                ),
                "    联系电话: {} | 联系邮箱: {}".format(
                    r["telephone"] or "-", r["email"] or "-"
                ),
                "    详情链接: {}".format(r["detail_url"]),
                "-" * 60,
            ]
        )
    return "\n".join(lines)


def format_html(records: List[Dict[str, Any]], list_page_url: str) -> str:
    cards = []
    for r in records:
        badge_color = "#999999" if r["is_expired"] else "#1677ff"
        status_text = "已过期" if r["is_expired"] else "未过期 / 可报名"
        card = """
        <div style="border:1px solid #e5e7eb;border-radius:8px;padding:16px;margin-bottom:14px;background:#ffffff;">
          <div style="font-size:16px;font-weight:bold;color:#111827;margin-bottom:8px;">
            <span style="display:inline-block;padding:2px 8px;border-radius:4px;background:{badge_color};color:#fff;font-size:12px;margin-right:8px;">{exam_type}类 · {status_text}</span>
            {name}
          </div>
          <table style="width:100%;border-collapse:collapse;font-size:13px;color:#374151;line-height:1.7;">
            <tr><td style="width:90px;color:#6b7280;">组织单位：</td><td>{organizer}</td></tr>
            <tr><td style="color:#6b7280;">考试地点：</td><td>{exam_area}</td></tr>
            <tr><td style="color:#6b7280;">报名时间：</td><td><strong>{signup_start}</strong> 至 <strong>{signup_end}</strong></td></tr>
            <tr><td style="color:#6b7280;">考试时间：</td><td>{exam_date}（名额上限：{max_num}）</td></tr>
            <tr><td style="color:#6b7280;">联系方式：</td><td>电话：{telephone} / 邮箱：{email}</td></tr>
            <tr><td style="color:#6b7280;">发布时间：</td><td>{create_date}</td></tr>
          </table>
          <div style="margin-top:10px;">
            <a href="{detail_url}" style="display:inline-block;padding:6px 12px;background:#1677ff;color:#fff;text-decoration:none;border-radius:4px;font-size:13px;">查看公告详情</a>
          </div>
        </div>
        """.format(
            badge_color=badge_color,
            exam_type=html.escape(r["exam_type"]),
            status_text=status_text,
            name=html.escape(r["name"]),
            organizer=html.escape(r["organizer"] or "-"),
            exam_area=html.escape(r["exam_area"] or "-"),
            signup_start=html.escape(r["signup_start"] or "-"),
            signup_end=html.escape(r["signup_end"] or "-"),
            exam_date=html.escape(r["exam_date"] or "-"),
            max_num=html.escape(str(r["max_num"])),
            telephone=html.escape(r["telephone"] or "-"),
            email=html.escape(r["email"] or "-"),
            create_date=html.escape(r["create_date"] or "-"),
            detail_url=html.escape(r["detail_url"]),
        )
        cards.append(card)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:'PingFang SC','Microsoft YaHei',Arial,sans-serif;background:#f3f4f6;padding:20px;margin:0;">
  <div style="max-width:720px;margin:0 auto;">
    <h2 style="color:#111827;margin:0 0 12px 0;">CRAC B类业余无线电开考新通知（共 {count} 条）</h2>
    <p style="font-size:13px;color:#6b7280;margin:0 0 16px 0;">
      检测时间：{now_str} ｜ <a href="{list_page_url}" style="color:#1677ff;">打开官网考试信息列表</a>
    </p>
    {cards_html}
  </div>
</body>
</html>""".format(
        count=len(records),
        now_str=now_str,
        list_page_url=html.escape(list_page_url),
        cards_html="".join(cards),
    )


def send_email(
    email_cfg: Dict[str, Any],
    subject: str,
    plain_body: str,
    html_body: str,
    logger: logging.Logger,
) -> None:
    if not email_cfg.get("enabled", False):
        logger.info("邮件提醒未启用（email.enabled=false），跳过发送邮件。")
        return

    host = email_cfg["smtp_host"]
    port = int(email_cfg["smtp_port"])
    username = email_cfg["username"]
    password = email_cfg["password"]
    to_addrs = email_cfg["to_addrs"]
    from_name = email_cfg.get("from_name", "CRAC 考试监测助手")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header(from_name, "utf-8")), username))
    msg["To"] = ", ".join(to_addrs)

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if email_cfg.get("use_ssl", True):
        server = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
        server.starttls()

    try:
        server.login(username, password)
        server.sendmail(username, to_addrs, msg.as_string())
        logger.info("邮件发送成功 -> %s", ", ".join(to_addrs))
    finally:
        try:
            server.quit()
        except Exception:
            pass


def send_webhook(
    webhook_cfg: Dict[str, Any],
    subject: str,
    plain_body: str,
    logger: logging.Logger,
) -> None:
    if not webhook_cfg.get("enabled", False) or not webhook_cfg.get("url"):
        return

    wtype = webhook_cfg.get("type", "generic").lower()
    if wtype in ("dingtalk", "wecom"):
        body = {"msgtype": "text", "text": {"content": "{}\n\n{}".format(subject, plain_body)}}
    elif wtype == "feishu":
        body = {"msg_type": "text", "content": {"text": "{}\n\n{}".format(subject, plain_body)}}
    else:
        body = {"title": subject, "content": plain_body}

    req = urllib.request.Request(
        webhook_cfg["url"],
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=UTF-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        logger.info("Webhook 推送成功，HTTP %s", resp.status)


def run_check(
    cfg: Dict[str, Any],
    logger: logging.Logger,
    dry_run: bool = False,
    init_only: bool = False,
) -> int:
    state_path = resolve_path(cfg["storage"]["state_file"])
    state = load_state(state_path)
    seen_ids = state["seen_ids"]  # type: Dict[str, Any]

    matched = fetch_matching_exams(cfg, logger)
    new_records = [r for r in matched if r["advice_id"] not in seen_ids]

    logger.info(
        "本次筛选命中 %d 条符合条件的考试，其中新增 %d 条。",
        len(matched),
        len(new_records),
    )

    if dry_run:
        safe_print(format_plain_text(matched, cfg["api"]["list_page_url"]))
        return len(new_records)

    if init_only:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for r in matched:
            seen_ids[r["advice_id"]] = {
                "name": r["name"],
                "exam_type": r["exam_type"],
                "create_date": r["create_date"],
                "recorded_at": now_str,
            }
        state["last_check"] = now_str
        save_state(state_path, state)
        logger.info("初始化基线完成，已记录 %d 条现有公告（未发送通知）。", len(matched))
        return 0

    if new_records:
        first_title = new_records[0]["name"]
        subject = "[CRAC B类开考提醒] 新增 {} 条考试公告 - {}".format(
            len(new_records), first_title
        )
        plain_body = format_plain_text(new_records, cfg["api"]["list_page_url"])
        html_body = format_html(new_records, cfg["api"]["list_page_url"])

        safe_print(plain_body)
        send_email(cfg.get("email", {}), subject, plain_body, html_body, logger)
        send_webhook(cfg.get("webhook", {}), subject, plain_body, logger)

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for r in new_records:
            seen_ids[r["advice_id"]] = {
                "name": r["name"],
                "exam_type": r["exam_type"],
                "create_date": r["create_date"],
                "notified_at": now_str,
            }
        state["last_check"] = now_str
        save_state(state_path, state)
    else:
        state["last_check"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        save_state(state_path, state)

    return len(new_records)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="CRAC 业余无线电 B类考试开考城市自动监测工具 (Linux)"
    )
    parser.add_argument(
        "-c",
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="配置文件路径（默认: 同目录 config.json）",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="执行单次检查后退出（推荐配合 cron / systemd timer 使用）",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="常驻轮询模式，按配置的 interval_minutes 循环检查",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="试运行：打印当前符合条件的 B 类考试，不发通知、不写状态文件",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="初始化基线：把当前已有公告写入 state.json，不发邮件",
    )
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="发送一封测试邮件，验证 SMTP 配置是否正确",
    )
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    log_path = resolve_path(cfg["storage"]["log_file"])
    logger = setup_logger(log_path)

    if args.test_email:
        email_cfg = dict(cfg.get("email", {}))
        email_cfg["enabled"] = True
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        send_email(
            email_cfg,
            "[CRAC B类开考提醒] 邮件配置测试成功",
            "这是一封来自 CentOS 7.9 CRAC B类考试监测工具的测试邮件。\n发送时间：{}".format(
                now_str
            ),
            "<h3>CRAC B类考试监测工具 (Linux)</h3><p>邮件配置测试成功！</p><p>发送时间：{}</p>".format(
                now_str
            ),
            logger,
        )
        return 0

    if args.daemon:
        logger.info(
            "启动常驻轮询模式（每轮自动重新加载 config.json，修改配置无需重启）..."
        )
        while True:
            # 每轮重新读取配置：修改 config.json 后下一轮自动生效，无需重启进程
            try:
                cfg = load_config(Path(args.config))
            except Exception as e:
                logger.error("重新加载配置失败，沿用上一轮配置: %s", e)
            interval_min = max(
                1, int(cfg.get("schedule", {}).get("interval_minutes", 30))
            )
            try:
                run_check(cfg, logger, dry_run=args.dry_run, init_only=args.init)
            except Exception as e:
                logger.exception("本轮检查失败: %s", e)
            time.sleep(interval_min * 60)
    else:
        try:
            run_check(cfg, logger, dry_run=args.dry_run, init_only=args.init)
            return 0
        except Exception as e:
            logger.exception("检查失败: %s", e)
            return 1


if __name__ == "__main__":
    sys.exit(main())

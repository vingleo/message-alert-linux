# CRAC B 类业余无线电考试监测工具（CentOS 7.9 / Linux 版）

本目录为针对 **CentOS 7.9** 服务器专门适配的版本，已针对以下 Linux 服务器常见环境问题做了兼容处理：
- **兼容 Python 3.6.8+**：CentOS 7.9 官方 `yum install -y python3` 默认安装 Python 3.6.8，本脚本**零第三方依赖**，纯标准库运行。
- **兼容 `LANG=C` 编码环境**：在 `cron` / `systemd` 非交互环境下输出中文不会触发 `UnicodeEncodeError`。
- **Unix LF 换行符**：所有 `.py` / `.sh` / `.service` / `.timer` 均采用 LF 换行符，上传后可直接执行。

---

## 1. 目录结构

```text
message-alert-linux/
├── crac_monitor.py       # 核心监测脚本（Python 3.6+ 兼容，零依赖）
├── config.json           # 实际生效配置文件
├── config.example.json   # 配置模板
├── setup_cron.sh         # 一键注册 cron 定时任务脚本（推荐）
├── crac-monitor.service  # systemd 服务单元模板
├── crac-monitor.timer    # systemd 定时器模板（每 30 分钟触发）
└── README.md             # 本文档
```

---

## 2. CentOS 7.9 部署步骤

### 步骤 1：上传程序到服务器
建议上传至 `/opt/message-alert-linux`：
```bash
scp -r message-alert-linux root@你的服务器IP:/opt/
```

### 步骤 2：确认并安装 Python 3
登录 CentOS 7.9 服务器后执行：
```bash
python3 --version || sudo yum install -y python3
```
> CentOS 7.9 默认安装 Python 3.6.8，完全满足要求，无需 `pip install` 任何依赖。

### 步骤 3：试运行验证网络与抓取
```bash
cd /opt/message-alert-linux
python3 crac_monitor.py --dry-run
```
看到正常输出当前未过期的 B 类考试列表，即说明服务器访问官网接口正常。

### 步骤 4：配置邮箱提醒并测试
编辑 `/opt/message-alert-linux/config.json`，将 `email.enabled` 改为 `true`，填入 SMTP 服务器、邮箱账号、授权码和收件人：
```bash
vi /opt/message-alert-linux/config.json
```
发送测试邮件并初始化基线（避免把历史公告全部发一遍）：
```bash
python3 crac_monitor.py --test-email
python3 crac_monitor.py --init
```

### 步骤 5：配置定时自动运行（二选一）

#### 方式 A：使用 `cron`（最简单、推荐）
```bash
cd /opt/message-alert-linux
bash setup_cron.sh 30
```
- 查看已注册任务：`crontab -l`
- 查看运行日志：`tail -f /opt/message-alert-linux/monitor.log`

#### 方式 B：使用 `systemd timer`（适合规范化运维）
如果部署路径不是 `/opt/message-alert-linux`，请先修改 `crac-monitor.service` 中的路径，然后执行：
```bash
sudo cp crac-monitor.service crac-monitor.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now crac-monitor.timer
```
常用管理命令：
```bash
# 查看定时器状态与下次触发时间
systemctl list-timers | grep crac-monitor

# 手动立即执行一次
sudo systemctl start crac-monitor.service

# 查看执行日志
journalctl -u crac-monitor.service -n 50 --no-pager
```

---

## 3. 常见问题排查

1. **服务器时间不准导致日志时间偏差**：
   ```bash
   sudo timedatectl set-timezone Asia/Shanghai
   ```
2. **SMTP 465 端口不通**：
   部分云服务器默认封禁 25 端口，但放行 465（SSL）端口。本工具默认使用 `smtp_port: 465` + `use_ssl: true`，可先用 `python3 crac_monitor.py --test-email` 验证。
3. **只关注特定省市**：
   修改 `config.json` 中的 `filter.city_keywords`，例如 `["广东", "广西", "浙江"]`，留空 `[]` 表示监测全国所有城市。

---

## 4. 修改 config.json 后是否需要重启？

**方式 A（cron）不需要重启。**

`setup_cron.sh` 注册的定时任务每次都会**重新启动一个全新的 `python3 crac_monitor.py --once` 进程**，
而配置是在进程启动时通过 `load_config()` 读取的，不存在常驻内存里的旧配置。
因此修改 `config.json` 保存后，**下一轮 cron 触发时（默认 ≤30 分钟）自动生效**，无需任何重启操作。

| 运行方式 | 修改 config.json 后如何生效 |
| --- | --- |
| cron（`--once`，方式 A） | 下一轮 cron 自动生效，**无需重启** |
| systemd timer（`--once`，方式 B） | 下次 timer 触发自动生效，**无需重启** |
| `--daemon` 常驻模式 | 每轮循环自动重新加载配置，**无需重启**（若配置文件写坏则沿用上一轮配置并记录 ERROR 日志） |

补充说明：

- **想立即生效**（不等下一轮 cron）：
  ```bash
  cd /opt/message-alert-linux && python3 crac_monitor.py --once
  ```
- **修改检查频率**：`config.json` 里的 `schedule.interval_minutes` **只对 `--daemon` 模式生效**，
  cron 的频率由 `setup_cron.sh` 的参数决定，需重新注册：
  ```bash
  bash setup_cron.sh 15      # 改为每 15 分钟检查一次
  ```
- **启用邮件前的历史公告不会补发**：即使之前 `email.enabled` 为 `false`，
  每轮检查也会把公告 ID 记入 `state.json`（去重基线）。因此启用邮件后，
  **只会对“启用之后新发布的公告”发信**，不会把已有十几个城市一次性全部发送。
  建议启用邮件后先执行一次 `python3 crac_monitor.py --test-email` 确认 SMTP 可用。
- **发送失败会自动重试**：邮件发送异常时本轮不会写入 `state.json`，
  下一轮 cron 会重新检测并发送，直到成功为止。

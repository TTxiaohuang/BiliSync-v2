# BiliSync v2

极简本地 YouTube → B站 自动搬运工具（个人自用版）。

## 特点

- **单栈极简**：Python (FastAPI + 原生 SQLite) + 零构建纯静态 3-Tab 前端，仅监听 `127.0.0.1:8010`。
- **单表状态机**：`tasks` 表作为唯一真相源，重启自动恢复中断任务。
- **串行审核 + 倒计时**：改写完成后停在待审核状态，支持可配置倒计时自动放行（设为 `0` 则永久等待手动确认），点开编辑即锁定倒计时，支持「重新 AI 生成」。
- **风控与容错**：网络/超时/429 指数退避自动重试；B站 Cookie 过期或账号风控自动暂停整个队列并告警；上传成功后自动清理本地文件，失败则保留文件以便免重下直接重传。

## 快速开始

```powershell
# 1. 安装依赖（首次）
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 2. （可选）从老项目 d:\BiliSync 迁移历史去重记录、Cookies 和 AI 配置
.\.venv\Scripts\python scripts\import_v1.py

# 3. 启动（默认 127.0.0.1:8010，自动打开浏览器）
.\.venv\Scripts\python run.py
```

## 运行测试

```powershell
.\.venv\Scripts\python -m pytest tests/ -q
```

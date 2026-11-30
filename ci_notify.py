# ============================================================
# ci_notify.py — GitHub Actions 用的告警信（Signal-Source）
#
# 用法（只在 workflow 裡呼叫）：
#   python ci_notify.py failure "每日情報收集"   # job 失敗時寄信
#   python ci_notify.py check-daily              # 收集成功但有來源異常時寄信
#
# check-daily 讀最新一次 collect_runs（逐來源抓取統計）與今天新增的文章，
# 有以下任一情況就寄一封信，主旨以「⚠️ Signal-Source」開頭：
#   - 任一來源 status = error（抓取失敗）
#   - 全部來源合計新增 0 篇
#   - 某來源今天新增 ≥ 3 篇（非 junk）但全部抓不到內文（2026-11 Tom's 歸零 24 天沒人發現）
#
# 寄信失敗只印警告、不讓 job 失敗（告警本身不能變成新的故障點）。
# ============================================================

import os
import sys
import sqlite3
import smtplib
from email.mime.text import MIMEText

DB_PATH = "data/industry_radar.db"
# 這些來源本來就沒有 Jina 全文（或付費），不檢查「抓不到內文」
NO_CONTENT_EXEMPT = {"sec_edgar", "tw_revenue", "semianalysis"}
NO_CONTENT_MIN_ARTICLES = 3


def _run_url() -> str:
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    return f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else "(無執行連結)"


def send_alert(subject: str, body: str) -> None:
    sender = os.environ.get("EMAIL_SENDER", "")
    password = os.environ.get("EMAIL_PASSWORD", "")
    receivers = [r.strip() for r in os.environ.get("EMAIL_RECEIVERS", "").split(",") if r.strip()]
    if not (sender and password and receivers):
        print("⚠️ 缺少 EMAIL_* 環境變數，無法寄告警信")
        return

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(receivers)
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
            server.starttls()
            server.login(sender, password)
            server.sendmail(sender, receivers, msg.as_string())
        print(f"📧 已寄出告警信：{subject}")
    except Exception as e:
        print(f"⚠️ 告警信寄送失敗：{e}")


def notify_failure(job_name: str) -> None:
    send_alert(
        f"⚠️ Signal-Source {job_name} 失敗",
        f"GitHub Actions「{job_name}」執行失敗。\n\n錯誤日誌：{_run_url()}\n\n修好之前每天都會收到這封信。",
    )


def find_problems(conn: sqlite3.Connection) -> list[str]:
    """回傳最新一次 collect 的異常描述（空清單代表正常）"""
    row = conn.execute("SELECT MAX(run_at) FROM collect_runs").fetchone()
    if not row or not row[0]:
        return ["collect_runs 沒有任何紀錄"]
    run_at = row[0]

    problems = []
    for src, msg in conn.execute(
        "SELECT source_type, error_msg FROM collect_runs WHERE run_at = ? AND status = 'error'", (run_at,)
    ):
        problems.append(f"{src} 抓取失敗：{(msg or '')[:150]}")

    total_inserted = conn.execute(
        "SELECT COALESCE(SUM(inserted), 0) FROM collect_runs WHERE run_at = ?", (run_at,)
    ).fetchone()[0]
    if total_inserted == 0:
        problems.append("所有來源合計新增 0 篇")

    # 這次 run 新增的文章：created_at 在 run_at 之後
    for src, total, none in conn.execute(
        """
        SELECT source_type, COUNT(*),
               SUM(CASE WHEN COALESCE(content_completeness, 'headline_only') = 'headline_only' THEN 1 ELSE 0 END)
        FROM articles
        WHERE created_at >= ? AND COALESCE(is_junk, 0) = 0
        GROUP BY source_type
        """,
        (run_at,),
    ):
        if src in NO_CONTENT_EXEMPT:
            continue
        if total >= NO_CONTENT_MIN_ARTICLES and none == total:
            problems.append(f"{src} 今天 {total} 篇全部抓不到內文")
    return problems


def check_daily() -> None:
    try:
        conn = sqlite3.connect(DB_PATH)
        problems = find_problems(conn)
        conn.close()
    except Exception as e:
        send_alert("⚠️ Signal-Source 每日收集：無法讀取資料庫", f"錯誤：{e}\n\n{_run_url()}")
        return

    if not problems:
        print("✅ 每日收集來源檢查：無異常")
        return
    print("⚠️ 來源異常：\n  " + "\n  ".join(problems))
    send_alert(
        f"⚠️ Signal-Source 每日收集有 {len(problems)} 項異常",
        "今天的收集執行完成，但有以下異常：\n\n- " + "\n- ".join(problems) + f"\n\n執行日誌：{_run_url()}",
    )


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "failure":
        notify_failure(sys.argv[2] if len(sys.argv) > 2 else "GitHub Actions")
    elif mode == "check-daily":
        check_daily()
    else:
        print("用法：python ci_notify.py failure <job 名稱> | check-daily")

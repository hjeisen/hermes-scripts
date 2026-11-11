#!/usr/bin/env python3
"""
Gmail Monitor Agent
- Polls Gmail for emails from monitored senders
- Tracks seen email IDs to avoid duplicates
- Sends Discord webhook notifications
- Runs continuously in the background
"""
import json
import time
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# --- Configuration ---
WEBHOOK_URL = "https://discord.com/api/webhooks/1561477251831304312/YF3QUO9-FcC0VpG7RjY54mjxdvTRMk__TDg1yiv7AMwAao4i_G1Sg3guxYUmeCfpii0t"

# Senders to monitor
MONITORED_SENDERS = [
    "anthonyalcazar7@gmail.com",
    "jackiegaleano22@gmail.com",
]

# Sleep window: don't check Gmail between these hours (local time)
# Format: (start_hour, start_minute, end_hour, end_minute)
# Example: (23, 30, 6, 0) means 11:30 PM to 6:00 AM
SLEEP_WINDOW = (23, 30, 6, 0)

# Timezone for local time (America/Los_Angeles for Pacific Time)
TIMEZONE = "America/Los_Angeles"

# State file to track seen email IDs
STATE_FILE = Path("/opt/data/gmail_monitor_state.json")

# Poll interval in seconds (600 = 10 minutes)
POLL_INTERVAL = 600

# Log file
LOG_FILE = Path("/opt/data/gmail_monitor.log")

# Gmail search syntax for checking multiple senders
# Using OR with from: operator
SEARCH_QUERY = " OR ".join(f"from:{sender}" for sender in MONITORED_SENDERS)

# --- Error notification configuration ---
# Send error notifications when this many consecutive failures occur
ERROR_NOTIFY_THRESHOLD = 3
# Track consecutive failures for login/error notification throttling
consecutive_failures = 0

# --- Google Workspace setup ---
TOKEN_PATH = Path("/opt/data/google_token.json")


def load_token():
    """Load the authenticated token."""
    if not TOKEN_PATH.exists():
        raise RuntimeError("Google OAuth token not found. Run setup first.")
    return TOKEN_PATH.read_text(encoding="utf-8")


def load_state():
    """Load seen email IDs from state file."""
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            return data.get("seen_emails", [])
        except Exception:
            pass
    return []


def save_state(seen_emails):
    """Save seen email IDs to state file."""
    STATE_FILE.write_text(
        json.dumps({"seen_emails": seen_emails, "updated": datetime.now(timezone.utc).isoformat()}, indent=2),
        encoding="utf-8"
    )


def is_in_sleep_window():
    """Check if current local time falls within the sleep window."""
    local_tz = ZoneInfo(TIMEZONE)
    now = datetime.now(local_tz)
    start_h, start_m, end_h, end_m = SLEEP_WINDOW
    current_minute = now.hour * 60 + now.minute
    start_minute = start_h * 60 + start_m
    end_minute = end_h * 60 + end_m
    if start_h < end_h or (start_h == end_h and start_m <= end_m):
        return start_minute <= current_minute <= end_minute
    else:
        return current_minute >= start_minute or current_minute <= end_minute


def send_discord_webhook(content, username="Gmail Monitor"):
    """Send a notification to Discord via webhook using curl."""
    payload = {
        "content": content,
        "username": username,
        "avatar_url": "https://example.com/gmail-monitor.png"
    }
    import subprocess
    cmd = [
        "curl", "-s", "-X", "POST",
        "-H", "Content-Type: application/json",
        "-d", json.dumps(payload),
        WEBHOOK_URL
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            return True
        else:
            print(f"Webhook error: {result.stderr}", flush=True)
            return False
    except Exception as e:
        print(f"Webhook exception: {e}", flush=True)
        return False


def check_gmail_with_auth_check():
    """Check Gmail for new emails and validate authentication.
    
    Returns:
        dict with 'success' (bool), 'emails' (list), 'error_type' (str), 'details' (str)
    """
    import subprocess
    import json
    
    gapi_python = "/opt/hermes/.venv/bin/python3"
    
    cmd = [
        gapi_python, "/opt/data/skills/productivity/google-workspace/scripts/google_api.py",
        "gmail", "search", f"({SEARCH_QUERY})", "--max", "20"
    ]
    
    result = subprocess.run(cmd, capture_output=True, text=True)
    
    if result.returncode != 0:
        stderr = result.stderr.lower()
        if "token_revoked" in stderr or "expired" in stderr or "invalid_grant" in stderr:
            return {"success": False, "emails": [], "error_type": "auth_failed", "details": result.stderr}
        elif "no token" in stderr or "not found" in stderr:
            return {"success": False, "emails": [], "error_type": "no_token", "details": result.stderr}
        else:
            return {"success": False, "emails": [], "error_type": "auth_failed", "details": result.stderr}
    
    try:
        emails = json.loads(result.stdout)
        return {"success": True, "emails": emails, "error_type": None, "details": ""}
    except json.JSONDecodeError:
        return {"success": False, "emails": [], "error_type": "unknown_error", "details": result.stdout}


def send_error_notification(error_type, details):
    """Send a Discord notification for Gmail login/auth failures."""
    messages = {
        "no_token": f":**Gmail Login Failed:** No token found. Run `setup.py --check` and re-authenticate.",
        "token_expired": f":**Gmail Token Expired:** The OAuth token has expired. Re-run setup to re-authenticate.",
        "auth_failed": f":warning:**Gmail Login Failed:** Unable to authenticate to Gmail. {details}",
        "network_error": f":**Gmail Network Error:** {details}",
        "unknown_error": f":**Gmail Unknown Error:** {details}",
    }
    
    message = messages.get(error_type, messages["unknown_error"])
    
    payload = {
        "content": f"❌ **{error_type.replace('_', ' ').title()}**\n> {message}",
        "username": "Gmail Monitor",
        "avatar_url": "https://example.com/gmail-monitor-error.png"
    }
    
    import subprocess
    cmd = [
        "curl", "-s", "-X", "POST",
        "-H", "Content-Type: application/json",
        "-d", json.dumps(payload),
        WEBHOOK_URL
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            print(f"  Sent Discord error notification: {error_type}", flush=True)
            return True
        else:
            print(f"  Webhook error: {result.stderr}", flush=True)
            return False
    except Exception as e:
        print(f"  Webhook exception: {e}", flush=True)
        return False


def format_email_for_discord(email):
    """Format an email as a Discord-friendly message."""
    from_field = email.get("from", "Unknown sender")
    subject = email.get("subject", "No subject")
    date = email.get("date", "Unknown date")
    snippet = email.get("snippet", "")
    
    if len(snippet) > 500:
        snippet = snippet[:500] + "..."
    
    message = (
        f"**New email from {from_field}**\n"
        f"📅 *{date}*\n"
        f"📧 *{subject}*\n"
        f"> {snippet}"
    )
    return message


def main():
    print(f"[{datetime.now().isoformat()}] Gmail Monitor starting...", flush=True)
    print(f"Monitoring senders: {', '.join(MONITORED_SENDERS)}", flush=True)
    print(f"Poll interval: {POLL_INTERVAL}s", flush=True)
    print(f"Sleep window: {SLEEP_WINDOW[0]}:{SLEEP_WINDOW[1]:02d} to {SLEEP_WINDOW[2]}:{SLEEP_WINDOW[3]:02d} ({TIMEZONE})", flush=True)
    
    seen_emails = load_state()
    print(f"Loaded {len(seen_emails)} previously seen emails", flush=True)
    
    new_count = 0
    consecutive_failures = 0
    auth_ok = False
    
    try:
        while True:
            try:
                local_tz = ZoneInfo(TIMEZONE)
                now = datetime.now(local_tz)
                current_minute = now.hour * 60 + now.minute
                start_minute = SLEEP_WINDOW[0] * 60 + SLEEP_WINDOW[1]
                end_minute = SLEEP_WINDOW[2] * 60 + SLEEP_WINDOW[3]
                
                if SLEEP_WINDOW[0] < SLEEP_WINDOW[2] or (SLEEP_WINDOW[0] == SLEEP_WINDOW[2] and SLEEP_WINDOW[1] <= SLEEP_WINDOW[3]):
                    in_sleep_window = start_minute <= current_minute <= end_minute
                else:
                    in_sleep_window = current_minute >= start_minute or current_minute <= end_minute
                
                if in_sleep_window:
                    print(f"[{datetime.now().isoformat()}] Sleeping (within window 23:30-06:00)", flush=True)
                    time.sleep(POLL_INTERVAL)
                    continue
                
                auth_ok = False
                result = check_gmail_with_auth_check()
                
                if result["success"]:
                    emails = result["emails"]
                    new_emails = []
                    
                    for email in emails:
                        email_id = email.get("id")
                        if email_id and email_id not in seen_emails:
                            seen_emails.append(email_id)
                            new_emails.append(email)
                            new_count += 1
                    
                    if new_emails:
                        print(f"[{datetime.now().isoformat()}] Found {len(new_emails)} new emails", flush=True)
                        save_state(seen_emails)
                        
                        for email in new_emails:
                            message = format_email_for_discord(email)
                            send_discord_webhook(message)
                            print(f"  Sent Discord notification for: {email.get('subject', 'No subject')}", flush=True)
                    
                    consecutive_failures = 0
                    auth_ok = True
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= ERROR_NOTIFY_THRESHOLD:
                        send_error_notification(result["error_type"], result["details"])
                        consecutive_failures = 0
                    else:
                        print(f"[{datetime.now().isoformat()}] Auth check failed (consecutive: {consecutive_failures})", flush=True)
                
                time.sleep(POLL_INTERVAL)
            except Exception as e:
                consecutive_failures += 1
                print(f"[{datetime.now().isoformat()}] Error: {e}", flush=True)
                if consecutive_failures >= ERROR_NOTIFY_THRESHOLD:
                    send_error_notification("unknown_error", str(e))
                    consecutive_failures = 0
                time.sleep(POLL_INTERVAL)
    
    except KeyboardInterrupt:
        print(f"[{datetime.now().isoformat()}] Shutting down...", flush=True)
        save_state(seen_emails)
        print(f"Final state: {len(seen_emails)} seen emails", flush=True)


if __name__ == "__main__":
    main()

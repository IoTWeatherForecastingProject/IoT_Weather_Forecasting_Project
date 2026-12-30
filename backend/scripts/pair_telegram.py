"""Find the private chat ID after the owner opens a one-time bot link."""
from getpass import getpass
from secrets import token_urlsafe
from time import monotonic
import re

from app.services.notification_channels import telegram_request


def main():
    token = getpass("Token từ BotFather (ẩn khi nhập): ").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        print("Token không đúng định dạng.")
        return 1
    challenge = token_urlsafe(18)
    try:
        bot = telegram_request(token, "getMe", {})["result"]
        print(f"Mở bằng tài khoản Telegram nhận cảnh báo → https://t.me/{bot['username']}?start={challenge}")
        print("Bấm Start trong vòng 2 phút. Công cụ chỉ lấy chat ID, không gửi tin nhắn.")
        deadline = monotonic() + 120
        offset = 0
        while monotonic() < deadline:
            response = telegram_request(token, "getUpdates", {
                "offset": offset, "timeout": 5, "allowed_updates": ["message"],
            }, timeout=10)
            for update in response["result"]:
                offset = update["update_id"] + 1
                message = update.get("message", {})
                chat = message.get("chat", {})
                if chat.get("type") == "private" and message.get("text") == f"/start {challenge}":
                    print(f"TELEGRAM_CHAT_ID={chat['id']}")
                    return 0
    except (OSError, ValueError, KeyError):
        print("Không đọc được bot. Kiểm tra token, mạng và dùng bot riêng chưa cài webhook.")
        return 1
    print("Hết thời gian ghép tài khoản. Chạy lại để lấy liên kết mới.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

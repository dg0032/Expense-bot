"""Convenience launcher for the Personal Expense Tracker & Excel Bot."""

import socket
import uvicorn


def _local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


if __name__ == "__main__":
    ip = _local_ip()
    print(f"Local URL:  http://127.0.0.1:8000")
    print(f"Mobile LAN: http://{ip}:8000")
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)

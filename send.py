"""Send the message prepared by `fellings.py --message FILE` to Telegram.

Usage: send.py FILE, with TELEGRAM_TOKEN and TELEGRAM_CHAT_ID in the environment.
Any failure raises, so the exit code is non-zero.
"""
import asyncio
import os
import sys
from pathlib import Path

from telegram import Bot, LinkPreviewOptions


async def main():
    async with Bot(os.environ["TELEGRAM_TOKEN"]) as bot:
        await bot.send_message(os.environ["TELEGRAM_CHAT_ID"], Path(sys.argv[1]).read_text(),
                               parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True))


asyncio.run(main())

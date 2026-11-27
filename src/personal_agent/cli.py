import asyncio

from personal_agent.graph import Reply, ask, build_assistant, reset_conversation
from personal_agent.config import load_settings
from personal_agent.context import UserContext
from personal_agent.services import build_services
from personal_agent.storage.factory import build_checkpointer

EXIT_COMMANDS = {"exit", "quit", "/exit"}


def _format_reply(reply: Reply) -> str:
    lines = [
        f"・{event['start_date']} {event['start_time'] or '整天'} {event['title']}"
        for artifact in reply.schedule
        for event in artifact["events"]
    ]
    if reply.schedule and not lines:
        lines = ["（這段時間沒有行程）"]
    return "\n".join([*lines, reply.text]).strip()


async def _chat_loop() -> None:
    settings = load_settings()
    if not settings.owner_user_id:
        raise SystemExit("請在 .env 設定 OWNER_USER_ID（你的 LINE user id）")
    services = build_services(settings)
    assistant = await build_assistant(services, build_checkpointer(settings))
    owner = UserContext(user_id=settings.owner_user_id, is_owner=True)
    print("私人助理（本機測試模式，以主人身分對話）。輸入 /reset 清除記憶，exit 離開。")
    while True:
        try:
            text = (await asyncio.to_thread(input, "\n你：")).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text in EXIT_COMMANDS:
            break
        if text == "/reset":
            await reset_conversation(assistant, owner.user_id)
            print("對話記憶已清除。")
            continue
        print(f"\n助理：{_format_reply(await ask(assistant, owner, text))}")


def main() -> None:
    asyncio.run(_chat_loop())


if __name__ == "__main__":
    main()

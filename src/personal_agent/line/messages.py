import html

from fastapi.responses import HTMLResponse
from linebot.v3.messaging import MessageAction, QuickReply, QuickReplyItem, TextMessage
from linebot.v3.messaging.models.message import Message

LINE_TEXT_LIMIT = 4900
HELP_COMMANDS = {"使用說明", "說明", "/help"}
LINE_MAX_MESSAGES_PER_REQUEST = 5
QUICK_REPLY_LABEL_LIMIT = 20
QUICK_REPLY_MAX_ITEMS = 13

CONFIRMATION_QUICK_REPLY = QuickReply(
    items=[
        QuickReplyItem(type="action", action=MessageAction(label="✅ 好", text="好")),
        QuickReplyItem(type="action", action=MessageAction(label="❌ 取消", text="取消")),
    ]
)

HELP_REPLY = """我可以幫你：
・行程：「明天下午三點開會」「下週哪天晚上有空」「把牙醫改到五點」
・記帳：「午餐 150」「這個月花多少」
・備忘：「記一下週五繳電話費」
・信件：「有什麼新信」「幫我回這封」
・天氣：「明天要帶傘嗎」
・圖片：傳海報或發票照片，我幫你排行程或記帳
・翻譯、潤稿、摘要長文

新增或修改行程、寄信前，我都會先問你確認。
下方選單可以一鍵看今天、這週或任一天的行程；說「重新設定」可以重新設定住家、公司和 Google 連結；說「重新開始」可以清除對話記憶。"""

NOT_INVITED_REPLY = "這是私人助理，目前只開放受邀的朋友使用。\n你的 LINE user id：{user_id}"
AGENT_ERROR_REPLY = "抱歉，我這邊出錯了，請稍後再試。"
IMAGE_DOWNLOAD_ERROR_REPLY = "抱歉，我讀不到這張圖片，可以再傳一次嗎？"
RESET_REPLY = "對話記憶已清除。"
RELOAD_REPLY = "prompt、skills 與外部連接已重新載入。"
ACCOUNT_LINKED_PUSH = "✅ 已連結 {display_name}：{account_label}\n現在可以問我行程、請我排行程或查信了。"

RESULT_PAGE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Buddy</title>
<style>body{{font-family:system-ui,sans-serif;display:flex;min-height:90vh;align-items:center;justify-content:center;margin:0;padding:24px;text-align:center;color:#1f2933}}
main{{max-width:360px}}h1{{font-size:1.4rem;margin-bottom:.5rem}}p{{color:#52606d;line-height:1.6}}</style></head>
<body><main><h1>{title}</h1><p>{message}</p></main></body></html>"""


def to_line_messages(text: str, quick_reply: QuickReply | None = None, leading: list[Message] | None = None) -> list[Message]:
    leading = leading or []
    chunks = [text[index : index + LINE_TEXT_LIMIT] for index in range(0, len(text), LINE_TEXT_LIMIT)] if text else []
    chunks = chunks[: LINE_MAX_MESSAGES_PER_REQUEST - len(leading)]
    last_index = len(chunks) - 1
    text_messages = [
        TextMessage(text=chunk, quickReply=quick_reply if index == last_index else None) for index, chunk in enumerate(chunks)
    ]
    return [*leading, *text_messages]


def result_page(title: str, message: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(RESULT_PAGE.format(title=html.escape(title), message=html.escape(message)), status_code=status_code)


def suggestion_quick_reply(suggestions: list[str]) -> QuickReply | None:
    if not suggestions:
        return None
    return QuickReply(
        items=[
            QuickReplyItem(type="action", action=MessageAction(label=suggestion[:QUICK_REPLY_LABEL_LIMIT], text=suggestion))
            for suggestion in suggestions[:QUICK_REPLY_MAX_ITEMS]
        ]
    )

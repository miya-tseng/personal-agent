from fastapi.responses import HTMLResponse

PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Buddy</title>
<style>
body{{font-family:system-ui,-apple-system,"PingFang TC","Noto Sans TC",sans-serif;margin:0;background:#f7f6f2;color:#1f2933}}
main{{max-width:680px;margin:0 auto;padding:40px 20px 64px;line-height:1.8}}
h1{{font-size:1.6rem;margin:0 0 8px}}h2{{font-size:1.1rem;margin:28px 0 6px}}
p,li{{color:#3e4c59}}nav a{{margin-right:16px;color:#06a050}}footer{{margin-top:40px;font-size:.85rem;color:#7b8794}}
</style></head>
<body><main>
<nav><a href="/">首頁</a><a href="/privacy">隱私權政策</a><a href="/terms">服務條款</a></nav>
{body}
<footer>最後更新：2026 年 12 月</footer>
</main></body></html>"""

HOME_BODY = """<h1>Buddy</h1>
<p>Buddy 是一個透過 LINE 使用的私人助理，只開放受邀的使用者使用。</p>
<h2>可以做什麼</h2>
<ul>
<li>查看、新增、修改 Google 日曆行程（新增、修改、刪除前都會先請你確認）</li>
<li>搜尋與閱讀 Gmail、建立草稿（寄信前會先請你確認）</li>
<li>依你的住家、上班地點與行程地點，提供各區的天氣</li>
<li>記帳、備忘、每天早上的行程與天氣摘要</li>
</ul>
<p>Google 帳號需要你本人在 LINE 中點選一次性連結並同意授權後才會連結，隨時可以跟 Buddy 說「取消連結」撤銷。</p>"""

PRIVACY_BODY = """<h1>隱私權政策</h1>
<h2>我們會取得哪些資料</h2>
<ul>
<li>你的 LINE 使用者 ID，以及你傳給 Buddy 的訊息與圖片</li>
<li>你授權後的 Google 日曆行程與 Gmail 郵件內容，只在你提出需求時讀取</li>
<li>你主動告訴 Buddy 的住家、上班地點、上班日、備忘與記帳資料</li>
</ul>
<h2>資料如何使用</h2>
<p>資料只用來回應你的要求，例如查行程、整理早安摘要、查詢天氣。訊息內容會傳送給 AI 模型服務（Google Gemini）產生回覆，地點文字會傳送給 Google 地理編碼服務換算成行政區。不會用於廣告，也不會出售或分享給其他第三方。</p>
<h2>Google 使用者資料</h2>
<p>Buddy 對 Google API 所取得資料的使用與傳輸，遵守 Google API Services User Data Policy，包含 Limited Use 規範。Google 授權憑證經過加密後儲存，只用於代表你存取你授權的日曆與郵件。</p>
<h2>資料保存與刪除</h2>
<p>資料儲存在 Google Cloud（Firestore）。你可以隨時跟 Buddy 說「取消連結」撤銷 Google 授權並刪除憑證，說「重新開始」清除對話記憶；需要刪除其他資料，請透過 LINE 告訴 Buddy 的管理者。</p>"""

TERMS_BODY = """<h1>服務條款</h1>
<p>Buddy 是個人非營利的私人助理服務，只開放受邀的使用者使用。</p>
<ul>
<li>服務依現況提供，不保證隨時可用或回覆完全正確，重要事項請自行確認。</li>
<li>新增、修改、刪除行程與寄送郵件等動作，都會在你確認後才執行。</li>
<li>請勿利用本服務從事違法或侵害他人權益的行為。</li>
<li>管理者可以隨時調整或停止服務，你也可以隨時封鎖 Buddy 並撤銷 Google 授權。</li>
</ul>"""


def static_page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(PAGE_TEMPLATE.format(title=title, body=body))

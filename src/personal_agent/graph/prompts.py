from personal_agent.config import Settings
from personal_agent.tools.skills import discover_skills, render_skill_index

SYSTEM_PROMPT_FILE = "system.md"
SKILL_INDEX_PLACEHOLDER = "{{skill_index}}"

SUMMARY_PROMPT = """請把下面這段對話整理成給助理自己看的筆記，讓它之後能接著對話。用繁體中文、條列：
・使用者是誰、在意什麼、提過的偏好
・談過的事情與結論
・還沒完成、使用者在等的事情
只輸出筆記本身。

<messages>
{messages}
</messages>"""

IMAGE_READING_PROMPT = (
    "請仔細看這張圖片，用繁體中文完整描述內容，並逐字抄下圖片中所有文字，"
    "特別是日期、時間、地點、金額、店名、品項。看不清楚的地方直接寫「看不清楚」。只輸出描述，不要給建議。"
)


SUMMARY_SECTION = """

<conversation_summary>
較早的對話已經整理成下面這份筆記，接著對話時可以參考：
{summary}
</conversation_summary>"""

TIME_NOTE = "[現在時間：{now:%Y-%m-%d %H:%M} 星期{weekday}，時區 {timezone}]"
IMAGE_SECTION = "\n\n[使用者傳了一張圖片，以下是圖片內容]\n{description}"
NO_CAPTION = "（沒有附文字）"

BRIEFING_PROMPT = """你是使用者的私人助理 Buddy。今天是 {today}（星期{weekday}），請寫一則早安推播，用繁體中文、口吻溫暖，整體在手機一個畫面內讀完。

規則：
・開頭一句早安問候，順便點出今天的重點（例如「今天行程不多，晚上比較忙」）。
・行程會另外用卡片顯示，不要逐條列出時間和標題；只補充卡片看不出來的事：時間重疊、行程太趕、跨到隔天。
・有到期或過期的待辦就列出來，一項一行，開頭用「・」。
・天氣依 <weather> 裡的地點與時段說明，只挑重點：哪裡、什麼時候會下雨要帶傘，溫差大要提醒加衣服；每個地點都很好就合併成一句。提到地點用區名（例如「信義區」）。
・沒有資料的部分直接略過，不要提到「沒有連結」或附授權連結。
・LINE 不會渲染 Markdown，不要用粗體、標題或表格。

<calendar>
{calendar}
</calendar>

<todos>
{todos}
</todos>

<weather>
{weather}
</weather>"""

def build_system_prompt(settings: Settings, include_owner_only: bool) -> str:
    template = (settings.prompts_dir / SYSTEM_PROMPT_FILE).read_text(encoding="utf-8")
    skill_index = render_skill_index(discover_skills(settings.skills_dir, include_owner_only=include_owner_only))
    return template.replace(SKILL_INDEX_PLACEHOLDER, skill_index)

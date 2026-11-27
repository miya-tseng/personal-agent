import glob
import io
import os
from dataclasses import dataclass
from pathlib import Path

from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    CreateRichMenuAliasRequest,
    PostbackAction,
    MessageAction,
    MessagingApi,
    MessagingApiBlob,
    RichMenuArea,
    RichMenuBounds,
    RichMenuRequest,
    RichMenuSize,
    RichMenuSwitchAction,
    UpdateRichMenuAliasRequest,
)

from personal_agent.calendar_picker import CURRENT_MONTH, MONTH_DATA_PREFIX
from personal_agent.config import load_settings

HELP_TEXT = "使用說明"
PICK_DATE_DATA = "pick-date:calendar"
TODAY_SCHEDULE_TEXT = "今天有什麼行程？"
WEEK_SCHEDULE_TEXT = "這週有什麼行程？"
CHAT_BAR_TEXT = "選單"
MENU_WIDTH = 2500
MENU_HEIGHT = 843
SUPERSAMPLE = 3

BACKGROUND = "#F8F4EE"
HAIRLINE = "#E7E0D5"
LABEL_COLOR = "#2B2A28"
ICON_STROKE = 15
DIVIDER_INSET = 190

PINGFANG_GLOB = "/System/Library/AssetsV2/*/*/AssetData/PingFang.ttc"
FALLBACK_FONTS = (
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
)


@dataclass(frozen=True)
class MenuButton:
    label: str
    icon: str
    accent: str
    message: str = ""
    switch_to: str = ""
    picks_date: bool = False


@dataclass(frozen=True)
class MenuPage:
    name: str
    alias: str
    buttons: tuple[MenuButton, ...]
    tile_size: int
    label_size: int
    icon_scale: float


MAIN_ALIAS = "buddy-main"
MORE_ALIAS = "buddy-more"

MAIN_PAGE = MenuPage(
    name="buddy-main-menu",
    alias=MAIN_ALIAS,
    tile_size=196,
    label_size=80,
    icon_scale=0.94,
    buttons=(
        MenuButton("今天", "sun", "#D08A2E", message=TODAY_SCHEDULE_TEXT),
        MenuButton("這週", "calendar", "#3E7CC9", message=WEEK_SCHEDULE_TEXT),
        MenuButton("選日期", "calendar_day", "#7A62C9", picks_date=True),
        MenuButton("新增", "plus", "#4C9470", message="我要新增行程"),
        MenuButton("更多", "more", "#6B6F78", switch_to=MORE_ALIAS),
    ),
)

MORE_PAGE = MenuPage(
    name="buddy-more-menu",
    alias=MORE_ALIAS,
    tile_size=172,
    label_size=68,
    icon_scale=0.82,
    buttons=(
        MenuButton("返回", "back", "#6B6F78", switch_to=MAIN_ALIAS),
        MenuButton("找空檔", "clock", "#7A62C9", message="這週哪天晚上有空？"),
        MenuButton("記帳", "wallet", "#4C9470", message="我要記帳"),
        MenuButton("查新信", "envelope", "#C9584E", message="有什麼新信？"),
        MenuButton("帳號", "person", "#3E7CC9", message="我連了哪些帳號？"),
        MenuButton("說明", "help", "#D08A2E", message=HELP_TEXT),
    ),
)

PAGES = (MAIN_PAGE, MORE_PAGE)


def _tint(hex_color: str, strength: float) -> tuple[int, int, int]:
    base = tuple(int(BACKGROUND[i : i + 2], 16) for i in (1, 3, 5))
    accent = tuple(int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return tuple(round(b + (a - b) * strength) for a, b in zip(accent, base))


def _label_font(size: int):
    from PIL import ImageFont

    configured = os.getenv("RICH_MENU_FONT")
    if configured:
        return ImageFont.truetype(configured, size)
    for pingfang in glob.glob(PINGFANG_GLOB):
        for index in range(32):
            try:
                font = ImageFont.truetype(pingfang, size, index=index)
            except OSError:
                break
            if font.getname() == ("PingFang TC", "Semibold"):
                return font
    for fallback in FALLBACK_FONTS:
        if Path(fallback).exists():
            return ImageFont.truetype(fallback, size)
    raise SystemExit("找不到中文字型，請用 RICH_MENU_FONT 指定一個 .ttf / .ttc 檔案路徑")


def _cell_bounds(page: MenuPage, index: int) -> tuple[int, int, int, int]:
    count = len(page.buttons)
    left = round(index * MENU_WIDTH / count)
    right = round((index + 1) * MENU_WIDTH / count)
    return left, 0, right, MENU_HEIGHT


def _round_cap(draw, x: float, y: float, stroke: float, color: str) -> None:
    draw.ellipse((x - stroke / 2, y - stroke / 2, x + stroke / 2, y + stroke / 2), fill=color)


def _stroke_line(draw, points: list[tuple[float, float]], stroke: float, color: str) -> None:
    draw.line(points, fill=color, width=round(stroke), joint="curve")
    for x, y in (points[0], points[-1]):
        _round_cap(draw, x, y, stroke, color)


def _draw_icon(draw, kind: str, cx: float, cy: float, scale: float, color: str) -> None:
    stroke = ICON_STROKE * scale

    def s(value: float) -> float:
        return value * scale

    if kind == "sun":
        core = s(25)
        draw.ellipse((cx - core, cy - core, cx + core, cy + core), fill=color)
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0), (0.71, 0.71), (-0.71, 0.71), (0.71, -0.71), (-0.71, -0.71)):
            _stroke_line(draw, [(cx + dx * s(44), cy + dy * s(44)), (cx + dx * s(58), cy + dy * s(58))], stroke, color)
    elif kind == "calendar":
        draw.rounded_rectangle((cx - s(56), cy - s(44), cx + s(56), cy + s(56)), radius=s(18), outline=color, width=round(stroke))
        draw.line((cx - s(56), cy - s(12), cx + s(56), cy - s(12)), fill=color, width=round(stroke))
        for x in (cx - s(26), cx + s(26)):
            draw.line((x, cy - s(62), x, cy - s(44)), fill=color, width=round(stroke))
            _round_cap(draw, x, cy - s(62), stroke, color)
        dot = s(9)
        for x, y in ((cx - s(26), cy + s(18)), (cx, cy + s(18)), (cx + s(26), cy + s(18))):
            draw.ellipse((x - dot, y - dot, x + dot, y + dot), fill=color)
    elif kind == "calendar_day":
        draw.rounded_rectangle((cx - s(56), cy - s(44), cx + s(56), cy + s(56)), radius=s(18), outline=color, width=round(stroke))
        draw.line((cx - s(56), cy - s(12), cx + s(56), cy - s(12)), fill=color, width=round(stroke))
        for x in (cx - s(26), cx + s(26)):
            draw.line((x, cy - s(62), x, cy - s(44)), fill=color, width=round(stroke))
            _round_cap(draw, x, cy - s(62), stroke, color)
        draw.rounded_rectangle((cx + s(4), cy + s(6), cx + s(34), cy + s(36)), radius=s(7), fill=color)
    elif kind == "plus":
        half = stroke * 0.6
        draw.rounded_rectangle((cx - half, cy - s(48), cx + half, cy + s(48)), radius=half, fill=color)
        draw.rounded_rectangle((cx - s(48), cy - half, cx + s(48), cy + half), radius=half, fill=color)
    elif kind == "more":
        dot = s(13)
        for offset in (-s(40), 0, s(40)):
            draw.ellipse((cx + offset - dot, cy - dot, cx + offset + dot, cy + dot), fill=color)
    elif kind == "back":
        _stroke_line(draw, [(cx + s(14), cy - s(40)), (cx - s(26), cy), (cx + s(14), cy + s(40))], stroke * 1.1, color)
    elif kind == "clock":
        radius = s(54)
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=color, width=round(stroke))
        _stroke_line(draw, [(cx, cy - s(30)), (cx, cy), (cx + s(24), cy + s(16))], stroke, color)
    elif kind == "wallet":
        draw.rounded_rectangle((cx - s(62), cy - s(44), cx + s(62), cy + s(48)), radius=s(18), outline=color, width=round(stroke))
        draw.rounded_rectangle((cx + s(18), cy - s(2), cx + s(62), cy + s(26)), radius=s(10), outline=color, width=round(stroke))
        dot = s(7)
        draw.ellipse((cx + s(36) - dot, cy + s(12) - dot, cx + s(36) + dot, cy + s(12) + dot), fill=color)
    elif kind == "envelope":
        draw.rounded_rectangle((cx - s(62), cy - s(42), cx + s(62), cy + s(42)), radius=s(14), outline=color, width=round(stroke))
        _stroke_line(draw, [(cx - s(48), cy - s(26)), (cx, cy + s(8)), (cx + s(48), cy - s(26))], stroke, color)
    elif kind == "person":
        head = s(24)
        draw.ellipse((cx - head, cy - s(40) - head, cx + head, cy - s(40) + head), fill=color)
        draw.chord((cx - s(52), cy + s(4), cx + s(52), cy + s(108)), start=180, end=360, fill=color)
    elif kind == "help":
        from PIL import ImageFont

        radius = s(54)
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=color, width=round(stroke))
        draw.text((cx, cy + s(2)), "?", font=_label_font(round(s(78))), fill=color, anchor="mm")


def render_page_image(page: MenuPage) -> bytes:
    from PIL import Image, ImageDraw

    scale = SUPERSAMPLE
    image = Image.new("RGB", (MENU_WIDTH * scale, MENU_HEIGHT * scale), BACKGROUND)
    draw = ImageDraw.Draw(image)
    label_font = _label_font(page.label_size * scale)
    tile_center_y = 330 * scale
    label_center_y = 615 * scale

    draw.line((0, 0, MENU_WIDTH * scale, 0), fill=HAIRLINE, width=3 * scale)
    for index, button in enumerate(page.buttons):
        left, _, right, _ = _cell_bounds(page, index)
        center_x = (left + right) / 2 * scale
        if index:
            x = left * scale
            draw.line((x, DIVIDER_INSET * scale, x, (MENU_HEIGHT - DIVIDER_INSET) * scale), fill=HAIRLINE, width=3 * scale)
        tile_half = page.tile_size / 2 * scale
        draw.rounded_rectangle(
            (center_x - tile_half, tile_center_y - tile_half, center_x + tile_half, tile_center_y + tile_half),
            radius=page.tile_size * 0.28 * scale,
            fill=_tint(button.accent, 0.13),
        )
        _draw_icon(draw, button.icon, center_x, tile_center_y, scale * page.icon_scale, button.accent)
        draw.text((center_x, label_center_y), button.label, font=label_font, fill=LABEL_COLOR, anchor="mm")

    image = image.resize((MENU_WIDTH, MENU_HEIGHT), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _action(button: MenuButton):
    if button.picks_date:
        return PostbackAction(label=button.label, data=f"{MONTH_DATA_PREFIX}{CURRENT_MONTH}")
    if button.switch_to:
        return RichMenuSwitchAction(label=button.label, richMenuAliasId=button.switch_to, data=f"switch:{button.switch_to}")
    return MessageAction(label=button.label, text=button.message)


def _page_request(page: MenuPage) -> RichMenuRequest:
    areas = []
    for index, button in enumerate(page.buttons):
        left, top, right, bottom = _cell_bounds(page, index)
        areas.append(
            RichMenuArea(bounds=RichMenuBounds(x=left, y=top, width=right - left, height=bottom - top), action=_action(button))
        )
    return RichMenuRequest(
        size=RichMenuSize(width=MENU_WIDTH, height=MENU_HEIGHT),
        selected=True,
        name=page.name,
        chatBarText=CHAT_BAR_TEXT,
        areas=areas,
    )


def _point_alias(messaging: MessagingApi, alias: str, rich_menu_id: str, existing_aliases: set[str]) -> None:
    if alias in existing_aliases:
        messaging.update_rich_menu_alias(alias, UpdateRichMenuAliasRequest(richMenuId=rich_menu_id))
    else:
        messaging.create_rich_menu_alias(CreateRichMenuAliasRequest(richMenuAliasId=alias, richMenuId=rich_menu_id))


def publish() -> dict[str, str]:
    settings = load_settings()
    page_names = {page.name for page in PAGES} | {"buddy-main-menu"}
    with ApiClient(Configuration(access_token=settings.line_channel_access_token)) as api_client:
        messaging = MessagingApi(api_client)
        blob = MessagingApiBlob(api_client)
        old_menus = [menu.rich_menu_id for menu in messaging.get_rich_menu_list().richmenus if menu.name in page_names]
        existing_aliases = {alias.rich_menu_alias_id for alias in messaging.get_rich_menu_alias_list().aliases}
        created: dict[str, str] = {}
        for page in PAGES:
            rich_menu_id = messaging.create_rich_menu(_page_request(page)).rich_menu_id
            blob.set_rich_menu_image(rich_menu_id, body=bytearray(render_page_image(page)), _headers={"Content-Type": "image/png"})
            created[page.alias] = rich_menu_id
        for alias, rich_menu_id in created.items():
            _point_alias(messaging, alias, rich_menu_id, existing_aliases)
        messaging.set_default_rich_menu(created[MAIN_ALIAS])
        for rich_menu_id in old_menus:
            messaging.delete_rich_menu(rich_menu_id)
    return created


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="建立 Buddy 的兩頁式 LINE 底部選單（主選單＋更多），並設為預設選單")
    parser.add_argument("--preview", type=Path, help="只輸出兩頁選單圖片到這個資料夾，不上傳到 LINE")
    arguments = parser.parse_args()

    if arguments.preview:
        arguments.preview.mkdir(parents=True, exist_ok=True)
        for page in PAGES:
            path = arguments.preview / f"{page.alias}.png"
            path.write_bytes(render_page_image(page))
            print(f"預覽圖：{path}")
        return

    created = publish()
    print("選單已上線：" + "、".join(f"{alias} → {rich_menu_id}" for alias, rich_menu_id in created.items()))


if __name__ == "__main__":
    main()

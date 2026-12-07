import glob
import io
import os
from dataclasses import dataclass
from pathlib import Path

from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    PostbackAction,
    MessageAction,
    MessagingApi,
    MessagingApiBlob,
    RichMenuArea,
    RichMenuBounds,
    RichMenuRequest,
    RichMenuSize,
)

from personal_agent.config import load_settings
from personal_agent.graph.shortcuts import TODAY_SCHEDULE_TEXT, WEEK_SCHEDULE_TEXT
from personal_agent.line.calendar_picker import CURRENT_MONTH, MONTH_DATA_PREFIX

CHAT_BAR_TEXT = "選單"
MENU_NAME = "buddy-menu"
RETIRED_MENU_NAMES = {"buddy-main-menu", "buddy-more-menu"}
RETIRED_ALIASES = {"buddy-main", "buddy-more"}
MENU_WIDTH = 2500
MENU_HEIGHT = 843
SUPERSAMPLE = 3
TILE_SIZE = 210
LABEL_SIZE = 84
ICON_SCALE = 1.0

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
    picks_date: bool = False


BUTTONS = (
    MenuButton("今天", "sun", "#D08A2E", message=TODAY_SCHEDULE_TEXT),
    MenuButton("這週", "calendar", "#3E7CC9", message=WEEK_SCHEDULE_TEXT),
    MenuButton("選日期", "calendar_day", "#7A62C9", picks_date=True),
)


def _tint(hex_color: str, strength: float) -> tuple[int, int, int]:
    def channels(color: str) -> tuple[int, int, int]:
        return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)

    (base_r, base_g, base_b), (accent_r, accent_g, accent_b) = channels(BACKGROUND), channels(hex_color)
    return (
        round(base_r + (accent_r - base_r) * strength),
        round(base_g + (accent_g - base_g) * strength),
        round(base_b + (accent_b - base_b) * strength),
    )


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


def _cell_bounds(index: int) -> tuple[int, int, int, int]:
    count = len(BUTTONS)
    left = round(index * MENU_WIDTH / count)
    right = round((index + 1) * MENU_WIDTH / count)
    return left, 0, right, MENU_HEIGHT


def _round_cap(draw, x: float, y: float, stroke: float, color: str) -> None:
    draw.ellipse((x - stroke / 2, y - stroke / 2, x + stroke / 2, y + stroke / 2), fill=color)


def _calendar_frame(draw, cx: float, cy: float, s, stroke: float, color: str) -> None:
    draw.rounded_rectangle((cx - s(56), cy - s(44), cx + s(56), cy + s(56)), radius=s(18), outline=color, width=round(stroke))
    draw.line((cx - s(56), cy - s(12), cx + s(56), cy - s(12)), fill=color, width=round(stroke))
    for x in (cx - s(26), cx + s(26)):
        draw.line((x, cy - s(62), x, cy - s(44)), fill=color, width=round(stroke))
        _round_cap(draw, x, cy - s(62), stroke, color)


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
        _calendar_frame(draw, cx, cy, s, stroke, color)
        dot = s(9)
        for x, y in ((cx - s(26), cy + s(18)), (cx, cy + s(18)), (cx + s(26), cy + s(18))):
            draw.ellipse((x - dot, y - dot, x + dot, y + dot), fill=color)
    elif kind == "calendar_day":
        _calendar_frame(draw, cx, cy, s, stroke, color)
        draw.rounded_rectangle((cx + s(4), cy + s(6), cx + s(34), cy + s(36)), radius=s(7), fill=color)


def render_menu_image() -> bytes:
    from PIL import Image, ImageDraw

    scale = SUPERSAMPLE
    image = Image.new("RGB", (MENU_WIDTH * scale, MENU_HEIGHT * scale), BACKGROUND)
    draw = ImageDraw.Draw(image)
    label_font = _label_font(LABEL_SIZE * scale)
    tile_center_y = 330 * scale
    label_center_y = 615 * scale

    draw.line((0, 0, MENU_WIDTH * scale, 0), fill=HAIRLINE, width=3 * scale)
    for index, button in enumerate(BUTTONS):
        left, _, right, _ = _cell_bounds(index)
        center_x = (left + right) / 2 * scale
        if index:
            x = left * scale
            draw.line((x, DIVIDER_INSET * scale, x, (MENU_HEIGHT - DIVIDER_INSET) * scale), fill=HAIRLINE, width=3 * scale)
        tile_half = TILE_SIZE / 2 * scale
        draw.rounded_rectangle(
            (center_x - tile_half, tile_center_y - tile_half, center_x + tile_half, tile_center_y + tile_half),
            radius=TILE_SIZE * 0.28 * scale,
            fill=_tint(button.accent, 0.13),
        )
        _draw_icon(draw, button.icon, center_x, tile_center_y, scale * ICON_SCALE, button.accent)
        draw.text((center_x, label_center_y), button.label, font=label_font, fill=LABEL_COLOR, anchor="mm")

    image = image.resize((MENU_WIDTH, MENU_HEIGHT), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _action(button: MenuButton):
    if button.picks_date:
        return PostbackAction(label=button.label, data=f"{MONTH_DATA_PREFIX}{CURRENT_MONTH}")
    return MessageAction(label=button.label, text=button.message)


def _menu_request() -> RichMenuRequest:
    areas = []
    for index, button in enumerate(BUTTONS):
        left, top, right, bottom = _cell_bounds(index)
        areas.append(
            RichMenuArea(bounds=RichMenuBounds(x=left, y=top, width=right - left, height=bottom - top), action=_action(button))
        )
    return RichMenuRequest(
        size=RichMenuSize(width=MENU_WIDTH, height=MENU_HEIGHT),
        selected=True,
        name=MENU_NAME,
        chatBarText=CHAT_BAR_TEXT,
        areas=areas,
    )


def publish() -> str:
    settings = load_settings()
    with ApiClient(Configuration(access_token=settings.line_channel_access_token)) as api_client:
        messaging = MessagingApi(api_client)
        blob = MessagingApiBlob(api_client)
        old_names = RETIRED_MENU_NAMES | {MENU_NAME}
        old_menus = [menu.rich_menu_id for menu in messaging.get_rich_menu_list().richmenus if menu.name in old_names]
        rich_menu_id = messaging.create_rich_menu(_menu_request()).rich_menu_id
        blob.set_rich_menu_image(rich_menu_id, body=render_menu_image(), _headers={"Content-Type": "image/png"})
        messaging.set_default_rich_menu(rich_menu_id)
        for alias in messaging.get_rich_menu_alias_list().aliases:
            if alias.rich_menu_alias_id in RETIRED_ALIASES:
                messaging.delete_rich_menu_alias(alias.rich_menu_alias_id)
        for old_menu_id in old_menus:
            messaging.delete_rich_menu(old_menu_id)
    return rich_menu_id


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="建立 Buddy 的 LINE 底部選單（今天、這週、選日期），並設為預設選單")
    parser.add_argument("--preview", type=Path, help="只輸出選單圖片到這個資料夾，不上傳到 LINE")
    arguments = parser.parse_args()

    if arguments.preview:
        arguments.preview.mkdir(parents=True, exist_ok=True)
        path = arguments.preview / f"{MENU_NAME}.png"
        path.write_bytes(render_menu_image())
        print(f"預覽圖：{path}")
        return

    print(f"選單已上線：{publish()}")


if __name__ == "__main__":
    main()

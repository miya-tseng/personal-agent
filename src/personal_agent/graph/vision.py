import base64
import logging
from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from personal_agent.graph.prompts import IMAGE_READING_PROMPT

logger = logging.getLogger(__name__)


class ImageReadingError(RuntimeError):
    pass


async def describe_image(models: Sequence[BaseChatModel], image: bytes, mime_type: str) -> str:
    message = HumanMessage(
        content=[
            {"type": "text", "text": IMAGE_READING_PROMPT},
            {"type": "image", "base64": base64.b64encode(image).decode("ascii"), "mime_type": mime_type},
        ]
    )
    last_error: Exception | None = None
    for model in models:
        try:
            return (await model.ainvoke([message])).text.strip()
        except Exception as error:
            last_error = error
            logger.warning("Image reading failed with one model, trying next: %r", error)
    raise ImageReadingError("All models failed to read the image") from last_error

from functools import lru_cache
from pathlib import Path

from fastembed import TextEmbedding
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.tools import BaseTool, tool
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from personal_agent.config import Settings, load_settings

COLLECTION_NAME = "personal_knowledge"
TEXT_SUFFIXES = {".md", ".txt"}
CHUNK_SIZE = 500
CHUNK_OVERLAP = 80
SEARCH_RESULT_COUNT = 5
CHINESE_AWARE_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""]


class FastEmbedEmbeddings(Embeddings):
    def __init__(self, model_name: str, cache_dir: str | None = None):
        self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)
        self._uses_e5_prefixes = "e5" in model_name.lower()

    def _prefixed(self, texts: list[str], prefix: str) -> list[str]:
        return [f"{prefix}{text}" for text in texts] if self._uses_e5_prefixes else texts

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.embed(self._prefixed(texts, "passage: "))]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.embed(self._prefixed([text], "query: ")))).tolist()


@lru_cache(maxsize=1)
def _embeddings(model_name: str, cache_dir: str | None) -> FastEmbedEmbeddings:
    return FastEmbedEmbeddings(model_name, cache_dir)


def open_vector_store(settings: Settings) -> Chroma:
    return Chroma(
        collection_name=COLLECTION_NAME,
        embedding_function=_embeddings(settings.embedding_model, settings.embedding_cache_dir),
        persist_directory=str(settings.vector_store_dir),
    )


def load_documents(knowledge_dir: Path) -> list[Document]:
    documents: list[Document] = []
    for path in sorted(knowledge_dir.rglob("*")):
        if not path.is_file():
            continue
        source = str(path.relative_to(knowledge_dir))
        suffix = path.suffix.lower()
        if suffix in TEXT_SUFFIXES:
            documents.append(Document(page_content=path.read_text(encoding="utf-8"), metadata={"source": source}))
        elif suffix == ".pdf":
            for page_number, page in enumerate(PdfReader(path).pages, start=1):
                text = page.extract_text() or ""
                if text.strip():
                    documents.append(Document(page_content=text, metadata={"source": source, "page": page_number}))
    return documents


def split_documents(documents: list[Document]) -> list[Document]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        separators=CHINESE_AWARE_SEPARATORS,
        keep_separator="end",
    )
    return splitter.split_documents(documents)


def rebuild_index(settings: Settings) -> int:
    chunks = split_documents(load_documents(settings.knowledge_dir))
    store = open_vector_store(settings)
    store.delete_collection()
    store = open_vector_store(settings)
    if chunks:
        store.add_documents(chunks)
    return len(chunks)


def _format_hit(document: Document) -> str:
    location = document.metadata["source"]
    if "page" in document.metadata:
        location += f" 第 {document.metadata['page']} 頁"
    return f'<document source="{location}">\n{document.page_content.strip()}\n</document>'


def build_knowledge_tools(settings: Settings) -> list[BaseTool]:
    @tool
    def search_knowledge(query: str) -> str:
        """Semantic search over the user's personal knowledge base (their notes, documents and PDFs). Use it for questions about the user's own domain, projects, notes or anything they may have written down. Write the query as a specific natural-language question or key phrase; search again with different wording if the first results are not relevant."""
        hits = open_vector_store(settings).similarity_search(query, k=SEARCH_RESULT_COUNT)
        if not hits:
            return "知識庫裡沒有找到相關內容。"
        return "\n\n".join(_format_hit(document) for document in hits)

    return [search_knowledge]


def ingest() -> None:
    settings = load_settings()
    settings.knowledge_dir.mkdir(parents=True, exist_ok=True)
    print(f"正在索引 {settings.knowledge_dir} ...（第一次會下載 embedding 模型，需要幾分鐘）")
    chunk_count = rebuild_index(settings)
    print(f"完成，共 {chunk_count} 個段落寫入向量資料庫。")

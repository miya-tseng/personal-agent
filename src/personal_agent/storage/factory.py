from personal_agent.config import Settings
from personal_agent.storage.base import Storage


def build_storage(settings: Settings) -> Storage:
    if settings.storage_backend == "memory":
        from personal_agent.storage.memory import build_in_memory_storage

        return build_in_memory_storage()
    from personal_agent.storage.firestore import build_firestore_storage

    return build_firestore_storage(settings.gcp_project, settings.firestore_database)


def build_checkpointer(settings: Settings):
    if settings.storage_backend == "memory":
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver()
    from langgraph_checkpoint_firestore import FirestoreSaver

    return FirestoreSaver(project_id=settings.gcp_project, checkpoints_collection="checkpoints")

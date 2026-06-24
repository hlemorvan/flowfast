from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "flowfast_workers",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    # On liste explicitement les fichiers contenant les tâches à charger
    include=["app.domains.tasks.tasks"]
)

# Optimisations Celery pour la production
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Évite de saturer le worker en ne prenant qu'une tâche à la fois par processus
    worker_prefetch_multiplier=1 
)

from app.workers.celery_app import celery_app


def test_celery_app_identity_and_broker():
    assert celery_app.main == "flowfast_workers"
    assert "app.domains.tasks.tasks" in celery_app.conf.include


def test_celery_app_serialization_and_worker_config():
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.result_serializer == "json"
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.timezone == "UTC"
    assert celery_app.conf.enable_utc is True
    assert celery_app.conf.worker_prefetch_multiplier == 1

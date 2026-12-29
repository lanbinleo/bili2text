import asyncio
import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from b2t.config import Settings
from b2t.database import AppDatabase
from b2t.library import WorkspaceLibrary
from b2t.models import SourceRef, TranscriptResult
from b2t.progress import ProgressReporter
from b2t.sse import event_stream
from b2t.tasks import TaskService
from b2t.web import create_app


class FakePipeline:
    def __init__(self, settings: Settings, provider: str, model: str) -> None:
        self.settings = settings
        self.provider = provider
        self.model = model

    def transcribe(self, source: str, *, prompt: str | None = None, output: Path | None = None, progress=None) -> TranscriptResult:
        source_id = hashlib.sha1(source.encode("utf-8")).hexdigest()[:12]
        transcript_path = self.settings.transcripts_original_dir / f"demo-{source_id}.txt"
        metadata_path = self.settings.metadata_dir / f"demo-{source_id}.json"
        transcript_path.write_text("demo text\n", encoding="utf-8")
        metadata_path.write_text("{}", encoding="utf-8")
        if progress is not None:
            progress.running("transcribing", message="transcribing", stage_progress=1.0)
        return TranscriptResult(
            source=SourceRef(raw_input=source, kind="bilibili", display_name="demo", url=source, bv="BV1xx411c7XD"),
            engine=self.provider,
            model=self.model,
            text="demo text",
            audio_path=self.settings.audio_dir / "demo.wav",
            transcript_path=transcript_path,
            metadata_path=metadata_path,
            video_path=self.settings.downloads_dir / "demo.mp4",
            metadata={"language": "zh", "download": {"title": "Demo Title"}},
        )


def build_test_app(tmp_path: Path):
    settings = Settings.from_workspace(tmp_path / ".b2t")
    database = AppDatabase(settings)
    library = WorkspaceLibrary(settings, database)
    service = TaskService(
        database=database,
        library=library,
        pipeline_factory=lambda provider, model: FakePipeline(settings, provider, model),
    )
    app = create_app(
        task_service=service,
        library=library,
        database=database,
        default_provider="sensevoice",
        default_model="base",
        language="zh-CN",
    )
    return app, service, database, library


def test_index_page_renders_form_and_video_list(tmp_path: Path) -> None:
    app, _, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    response = client.get("/")
    assert response.status_code == 200
    assert "Bilibili 视频转文字" in response.text
    assert 'value="sensevoice" data-model="base" selected' in response.text
    assert 'value="mimo" data-model="mimo-v2.5-asr"' in response.text
    assert 'value="volcengine" data-model="bigmodel"' in response.text
    assert "Videos" in response.text


def test_blank_form_model_uses_selected_provider(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    response = TestClient(app).post("/transcribe", data={"source": "BV1xx411c7XD", "provider": "mimo"})
    assert response.status_code == 200
    task, = service.list_tasks()
    assert service.wait_for_task(task.id).model == "mimo-v2.5-asr"


def test_api_transcribe_returns_task_and_video_can_be_edited(tmp_path: Path) -> None:
    app, service, database, library = build_test_app(tmp_path)
    client = TestClient(app)

    response = client.post(
        "/api/tasks/transcribe",
        json={
            "source": "https://www.bilibili.com/video/BV1xx411c7XD",
            "provider": "sensevoice",
            "model": "tiny",
            "prompt": "",
        },
    )
    assert response.status_code == 200
    task_id = response.json()["task_id"]

    task = service.wait_for_task(task_id)
    assert task.video_id is not None

    video_response = client.get("/api/videos")
    assert video_response.status_code == 200
    assert len(video_response.json()["items"]) == 1

    transcript_response = client.get(f"/api/videos/{task.video_id}/transcript")
    assert transcript_response.status_code == 200
    assert transcript_response.json()["text"] == "demo text\n"

    update_response = client.put(
        f"/api/videos/{task.video_id}/transcript",
        json={"text": "edited text"},
    )
    assert update_response.status_code == 200

    transcript_after = client.get(f"/api/videos/{task.video_id}/transcript")
    assert transcript_after.json()["text"] == "edited text\n"


def test_api_batch_transcribe_returns_multiple_tasks(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    response = client.post(
        "/api/tasks/batch",
        json={
            "source_text": "\n".join(
                [
                    "https://www.bilibili.com/video/BV1xx411c7XD",
                    "BV1yy411c7XD",
                ]
            ),
            "provider": "sensevoice",
            "model": "tiny",
            "prompt": "",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 2
    assert len(payload["items"]) == 2

    for item in payload["items"]:
        task = service.wait_for_task(item["id"])
        assert task.status == "completed"


def test_form_batch_transcribe_renders_batch_page(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    response = client.post(
        "/transcribe",
        data={
            "source": "BV1xx411c7XD\nBV1yy411c7XD",
            "provider": "whisper",
            "model": "small",
            "prompt": "",
        },
    )

    assert response.status_code == 200
    assert "已提交 2 个任务" in response.text
    assert "BV1xx411c7XD" in response.text
    assert "BV1yy411c7XD" in response.text
    for task in service.list_tasks():
        service.wait_for_task(task.id)


def test_api_supports_categories_tags_and_versions(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    task_id = client.post(
        "/api/tasks/transcribe",
        json={
            "source": "https://www.bilibili.com/video/BV1xx411c7XD",
            "provider": "whisper",
            "model": "small",
            "prompt": "",
        },
    ).json()["task_id"]
    task = service.wait_for_task(task_id)
    assert task.video_id is not None

    category = client.post("/api/categories", json={"name": "Research"}).json()
    assert category["name"] == "Research"
    tag = client.post("/api/tags", json={"name": "important"}).json()
    assert tag["name"] == "important"

    assign_category = client.post(
        f"/api/videos/{task.video_id}/category",
        json={"category_id": category["id"]},
    )
    assert assign_category.status_code == 200

    assign_tag = client.post(
        f"/api/videos/{task.video_id}/tags",
        json={"tag_id": tag["id"]},
    )
    assert assign_tag.status_code == 200

    versions = client.get(f"/api/videos/{task.video_id}/versions").json()["items"]
    assert len(versions) == 1

    client.put(f"/api/videos/{task.video_id}/transcript", json={"text": "second version"})
    versions = client.get(f"/api/videos/{task.video_id}/versions").json()["items"]
    assert len(versions) == 2

    activate = client.post(f"/api/videos/{task.video_id}/versions/{versions[-1]['id']}/activate")
    assert activate.status_code == 200


def test_api_exposes_task_events_and_filtered_video_queries(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    task_id = client.post(
        "/api/tasks/transcribe",
        json={
            "source": "https://www.bilibili.com/video/BV1xx411c7XD",
            "provider": "whisper",
            "model": "small",
            "prompt": "",
        },
    ).json()["task_id"]
    task = service.wait_for_task(task_id)
    assert task.video_id is not None

    events = client.get(f"/api/tasks/{task_id}/events")
    assert events.status_code == 200
    assert len(events.json()["items"]) >= 2
    assert events.json()["items"][0]["task_id"] == task_id

    category = client.post("/api/categories", json={"name": "Research"}).json()
    tag = client.post("/api/tags", json={"name": "important"}).json()
    client.post(f"/api/videos/{task.video_id}/category", json={"category_id": category["id"]})
    client.post(f"/api/videos/{task.video_id}/tags", json={"tag_id": tag["id"]})

    filtered = client.get(f"/api/videos?query=demo&category_id={category['id']}&tag_id={tag['id']}")
    assert filtered.status_code == 200
    assert len(filtered.json()["items"]) == 1
    assert filtered.json()["items"][0]["id"] == task.video_id


def test_api_supports_category_tag_crud_and_version_detail(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    task_id = client.post(
        "/api/tasks/transcribe",
        json={
            "source": "https://www.bilibili.com/video/BV1xx411c7XD",
            "provider": "whisper",
            "model": "small",
            "prompt": "",
        },
    ).json()["task_id"]
    task = service.wait_for_task(task_id)
    assert task.video_id is not None

    category = client.post("/api/categories", json={"name": "Research"}).json()
    updated_category = client.put(f"/api/categories/{category['id']}", json={"name": "Archive"}).json()
    assert updated_category["name"] == "Archive"

    tag = client.post("/api/tags", json={"name": "important"}).json()
    updated_tag = client.put(f"/api/tags/{tag['id']}", json={"name": "featured"}).json()
    assert updated_tag["name"] == "featured"

    client.put(f"/api/videos/{task.video_id}/transcript", json={"text": "edited once"})
    versions = client.get(f"/api/videos/{task.video_id}/versions").json()["items"]
    version_detail = client.get(f"/api/videos/{task.video_id}/versions/{versions[0]['id']}")
    assert version_detail.status_code == 200
    assert "text" in version_detail.json()

    delete_tag = client.delete(f"/api/tags/{updated_tag['id']}")
    assert delete_tag.status_code == 200
    delete_category = client.delete(f"/api/categories/{updated_category['id']}")
    assert delete_category.status_code == 200


def test_api_exposes_task_filters_and_video_metadata(tmp_path: Path) -> None:
    app, service, _, _ = build_test_app(tmp_path)
    client = TestClient(app)

    task_id = client.post(
        "/api/tasks/transcribe",
        json={
            "source": "https://www.bilibili.com/video/BV1xx411c7XD",
            "provider": "sensevoice",
            "model": "tiny",
            "prompt": "",
        },
    ).json()["task_id"]
    task = service.wait_for_task(task_id)
    assert task.video_id is not None

    filtered_tasks = client.get("/api/tasks?status=completed&provider=sensevoice")
    assert filtered_tasks.status_code == 200
    assert len(filtered_tasks.json()["items"]) == 1

    metadata = client.get(f"/api/videos/{task.video_id}/metadata")
    assert metadata.status_code == 200
    assert metadata.json()["engine"] == "sensevoice"


def test_stream_routes_replay_completed_tasks_and_close(tmp_path: Path) -> None:
    app, service, db, _ = build_test_app(tmp_path)
    client = TestClient(app)
    tasks = [
        service.submit_transcription(source=src, provider="whisper", model="small")
        for src in ("BV1xx411c7XD", "BV1yy411c7XD")
    ]
    first, second = [service.wait_for_task(t.id) for t in tasks]
    for url, expected in [
        (f"/api/tasks/{first.id}/stream", [first]),
        (f"/api/tasks/stream?ids={first.id},{second.id},{first.id}", [first, second]),
    ]:
        response = client.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        history = [e for task in expected for e in db.list_task_events(task.id)]
        assert events == sorted(history, key=lambda event: event["id"])
        assert {e["task_id"]: e["video_id"] for e in events if e["status"] == "completed"} == {
            task.id: task.video_id for task in expected
        }
    assert not service._listeners


def test_stream_validates_task_ids_before_opening(tmp_path: Path) -> None:
    app, _, _, _ = build_test_app(tmp_path)
    client = TestClient(app)
    assert client.get("/api/tasks/stream?ids=,").status_code == 400
    assert client.get("/api/tasks/stream?ids=missing").status_code == 404
    assert client.get("/api/tasks/missing/stream").status_code == 404
    ids = ",".join(str(i) for i in range(101))
    assert client.get("/api/tasks/stream", params={"ids": ids}).status_code == 400


def test_stream_interleaves_live_events_with_replay_and_cleans_up(tmp_path: Path) -> None:
    _, service, db, _ = build_test_app(tmp_path)
    ids = [
        db.create_task(kind="transcription", source_input=src, provider="whisper", model="small").id
        for src in ("one", "two")
    ]
    a, b = [ProgressReporter(tid, callback=service._handle_progress) for tid in ids]
    a.queued()
    b.queued()

    async def exercise() -> None:
        stream = event_stream(service, ids)
        received = [await anext(stream)]
        # A progress update arrives while the initial history is being consumed.
        a.running("transcribing")
        received.extend([await anext(stream), await anext(stream)])
        for reporter in (b, a):
            waiting = asyncio.create_task(anext(stream))
            await asyncio.to_thread(reporter.failed, "test failure")
            received.append(await waiting)
        assert [event async for event in stream] == []
        assert not service._listeners
        events = [json.loads(frame.split("data: ", 1)[1]) for frame in received]
        assert [e["task_id"] for e in events] == [ids[0], ids[1], ids[0], ids[1], ids[0]]
        assert len({e["id"] for e in events}) == 5

        disconnected = event_stream(service, ids)
        await anext(disconnected)
        await disconnected.aclose()
        assert not service._listeners

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))

import io
import tempfile
import threading
import time
from pathlib import Path

import pytest

from soasap import SoasapErrorSource, create_soasap_client
from soasap.internal.file_cache import FileCacheService, build_cache_file_path, compute_cache_id
from soasap.internal.flag_snapshot import parse_flag_snapshot
from soasap.internal.reconnect_backoff import ReconnectBackoff
from soasap.internal.sse_event_parser import MAX_BUFFER_CHARS, SseEventParser


@pytest.fixture
def temp_dir():
    with tempfile.TemporaryDirectory(prefix="soasap-test-") as directory:
        yield directory


def sse_http_opener(payload: str):
    body = f"data:{payload}\n\n".encode("utf-8")

    def opener(url: str, headers: dict[str, str], stop_event: threading.Event):
        stream = io.BytesIO(body)

        class Response:
            status = 200

            def read(self, size: int = -1) -> bytes:
                return stream.read(size)

            def close(self) -> None:
                stream.close()

        return Response()

    return opener


def blocking_http_opener():
    def opener(url: str, headers: dict[str, str], stop_event: threading.Event):
        stop_event.wait()
        raise InterruptedError("aborted")

    return opener


class TestSoasapClient:
    def test_returns_defaults_before_any_snapshot(self):
        client = create_soasap_client(api_key="test-key", preload=False, http_opener=blocking_http_opener())

        assert client.get_bool("missing") is False
        assert client.get_number("missing", 10) == 10
        assert client.get_string("missing", "d") == "d"
        assert client.get_json("missing", {"a": 1}) == {"a": 1}

    def test_applies_snapshot_from_mock_sse(self, temp_dir):
        client = create_soasap_client(
            api_key="test-key",
            preload=True,
            cache_directory=temp_dir,
            http_opener=sse_http_opener('{"new-checkout":true,"rate":42}'),
        )

        time.sleep(0.15)

        assert client.get_bool("new-checkout") is True
        assert client.get_number("rate") == 42
        assert client.get_flag("new-checkout") is True

        client.close()

    def test_loads_disk_cache_on_startup(self, temp_dir):
        cache = FileCacheService("disk-key", temp_dir)
        cache.save('{"cached":true}')

        client = create_soasap_client(
            api_key="disk-key",
            preload=False,
            cache_directory=temp_dir,
            http_opener=blocking_http_opener(),
        )

        assert client.get_bool("cached") is True
        client.close()

    def test_get_json_returns_object_and_array_values(self, temp_dir):
        client = create_soasap_client(
            api_key="json-key",
            preload=True,
            cache_directory=temp_dir,
            http_opener=sse_http_opener('{"cfg":{"theme":"dark"},"ids":[1,2]}'),
        )

        time.sleep(0.15)

        assert client.get_json("cfg") == {"theme": "dark"}
        assert client.get_json("ids") == [1, 2]
        assert client.get_json("missing", "fallback") == "fallback"

        client.close()

    def test_reports_parser_errors_for_invalid_payload(self, temp_dir):
        errors: list[SoasapErrorSource] = []

        client = create_soasap_client(
            api_key="parser-key",
            preload=True,
            cache_directory=temp_dir,
            http_opener=sse_http_opener("[1,2,3]"),
            on_error=lambda ctx: errors.append(ctx.source),
        )

        time.sleep(0.15)
        assert SoasapErrorSource.PARSER in errors
        client.close()

    def test_requires_api_key(self):
        with pytest.raises(ValueError, match="API key"):
            create_soasap_client(api_key="  ")


class TestFileCacheService:
    def test_compute_cache_id_returns_first_8_hex_chars(self):
        cache_id = compute_cache_id("test-api-key")
        assert len(cache_id) == 8
        assert all(ch in "0123456789abcdef" for ch in cache_id)
        assert compute_cache_id("test-api-key") == cache_id

    def test_build_cache_file_path_uses_hash_in_filename(self, temp_dir):
        path = build_cache_file_path("my-key", temp_dir)
        assert path == Path(temp_dir) / f"soasap_cache_{compute_cache_id('my-key')}.json"

    def test_try_load_returns_none_when_missing(self, temp_dir):
        cache = FileCacheService("key", temp_dir)
        assert cache.try_load() is None

    def test_save_and_try_load_round_trip(self, temp_dir):
        cache = FileCacheService("key", temp_dir)
        json_text = '{"feature":true}'
        cache.save(json_text)
        assert cache.try_load() == json_text
        assert cache.cache_file_path.read_text(encoding="utf-8") == json_text


class TestParseFlagSnapshot:
    def test_parses_flat_object(self):
        snap = parse_flag_snapshot('{"a":true,"b":42,"c":"x"}')
        assert snap is not None
        assert snap.flags["a"] is True
        assert snap.flags["b"] == 42
        assert snap.flags["c"] == "x"

    def test_rejects_array_root(self):
        assert parse_flag_snapshot("[1,2]") is None

    def test_rejects_scalar_root(self):
        assert parse_flag_snapshot('"hi"') is None
        assert parse_flag_snapshot("42") is None
        assert parse_flag_snapshot("null") is None

    def test_rejects_invalid_json(self):
        assert parse_flag_snapshot("{bad") is None

    def test_rejects_empty_input(self):
        assert parse_flag_snapshot("") is None
        assert parse_flag_snapshot("   ") is None


class TestReconnectBackoff:
    def test_increases_delay_sequence_up_to_30s_cap(self):
        backoff = ReconnectBackoff()
        delays = [backoff.next_delay_ms() for _ in range(6)]

        assert 800 <= delays[0] <= 1200
        assert 29800 <= delays[4] <= 30200
        assert 29800 <= delays[5] <= 30200

    def test_reset_restarts_sequence(self):
        backoff = ReconnectBackoff()
        backoff.next_delay_ms()
        backoff.next_delay_ms()
        backoff.reset()
        delay = backoff.next_delay_ms()
        assert 800 <= delay <= 1200


class TestSseEventParser:
    def test_completes_on_empty_line(self):
        parser = SseEventParser()
        parser.append_line('data:{"a":1}')
        complete, exceeded = parser.append_line("")
        assert complete is True
        assert exceeded is False
        assert parser.take_payload() == '{"a":1}'

    def test_ignores_comment_lines(self):
        parser = SseEventParser()
        complete, _ = parser.append_line(": ping")
        assert complete is False
        parser.append_line("data:ok")
        parser.append_line("")
        assert parser.take_payload() == "ok"

    def test_concatenates_multiple_data_lines(self):
        parser = SseEventParser()
        parser.append_line('data:{"x":')
        parser.append_line("data:1}")
        parser.append_line("")
        assert parser.take_payload() == '{"x":1}'

    def test_strips_optional_space_after_data_colon(self):
        parser = SseEventParser()
        parser.append_line("data: hello")
        parser.append_line("")
        assert parser.take_payload() == "hello"

    def test_detects_memory_cap_exceeded(self):
        parser = SseEventParser()
        big = "x" * MAX_BUFFER_CHARS
        parser.append_line(f"data:{big}")
        complete, exceeded = parser.append_line("data:x")
        assert complete is True
        assert exceeded is True

    def test_reset_clears_buffer(self):
        parser = SseEventParser()
        parser.append_line("data:partial")
        parser.reset()
        assert parser.buffer_length == 0

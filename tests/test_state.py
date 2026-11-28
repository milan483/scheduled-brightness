import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scheduled_brightness.config import DisplaySelector
from scheduled_brightness.state import RuntimeState, StateError, StateStore


class RuntimeStateTests(unittest.TestCase):
    def setUp(self):
        self.selector = DisplaySelector("External monitor", False)

    def test_rejects_inconsistent_or_out_of_range_values(self):
        invalid = (
            {"last_requested": 0},
            {"last_requested": True},
            {"override_value": 12000, "override_until": 10.0},
            {"override_value": 1500},
            {"override_value": 1500, "override_until": 10**1000},
            {"pending_previous": 1500},
            {"pending_previous": 1500, "pending_target": 1500},
            {
                "override_value": 1500,
                "override_until": 10.0,
                "pending_previous": 1000,
                "pending_target": 2000,
            },
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(StateError):
                RuntimeState(self.selector, 10000, **values)

    def test_validated_replace_rejects_invalid_values_and_unknown_fields(self):
        state = RuntimeState(self.selector, 10000, last_requested=4500)
        with self.assertRaises(StateError):
            state._replace(last_requested=0)
        with self.assertRaises(ValueError):
            state._replace(unexpected=1)
        self.assertEqual(state.last_requested, 4500)

    def test_round_trip_mapping_does_not_contain_ephemeral_dbus_name(self):
        state = RuntimeState(
            selector=self.selector,
            maximum=10000,
            last_requested=4500,
            override_value=5000,
            override_until=12345.0,
        )
        mapping = state.to_mapping()
        encoded = json.dumps(mapping)
        self.assertNotIn("display0", encoded)
        self.assertEqual(RuntimeState.from_mapping(mapping), state)

    def test_rejects_unknown_schema_and_unsupported_version(self):
        mapping = RuntimeState(self.selector, 10000).to_mapping()
        with self.assertRaises(StateError):
            RuntimeState.from_mapping({**mapping, "extra": 1})
        with self.assertRaises(StateError):
            RuntimeState.from_mapping({**mapping, "version": 2})


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.runtime = Path(self.temporary.name)
        os.chmod(self.runtime, 0o700)
        self.selector = DisplaySelector("External monitor", False)
        self.store = StateStore(self.runtime)

    def test_atomic_state_round_trip_and_permissions(self):
        state = RuntimeState(
            self.selector,
            10000,
            last_requested=4500,
            override_value=5000,
            override_until=20000.0,
        )
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            self.store.save(state)
            self.assertEqual(self.store.load(self.selector, 10000), state)

        self.assertEqual(Path(self.store.directory).stat().st_mode & 0o777, 0o700)
        state_path = Path(self.store.directory) / self.store._state_filename(self.selector)
        self.assertEqual(state_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(self.store.lock_path).stat().st_mode & 0o777, 0o600)

    def test_lock_contention_skips_second_invocation(self):
        second_store = StateStore(self.runtime)
        with self.store.locked() as first:
            self.assertTrue(first)
            with second_store.locked() as second:
                self.assertFalse(second)

    def test_missing_state_returns_none(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            self.assertIsNone(self.store.load(self.selector, 10000))

    def test_insecure_runtime_directory_is_rejected(self):
        os.chmod(self.runtime, 0o755)
        with self.assertRaises(StateError):
            with self.store.locked():
                pass

    def test_maximum_change_fails_closed_with_or_without_pending_write(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            self.store.save(RuntimeState(self.selector, 10000, last_requested=4500))
            with self.assertRaises(StateError):
                self.store.load(self.selector, 20000)
            self.store.save(RuntimeState(
                self.selector, 10000, pending_previous=4500, pending_target=5000
            ))
            with self.assertRaises(StateError):
                self.store.load(self.selector, 20000)

    def test_corrupt_state_fails_closed(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            self.store.save(RuntimeState(self.selector, 10000, last_requested=4500))
            path = Path(self.store.directory) / self.store._state_filename(self.selector)
            path.write_text("{not-json", encoding="utf-8")
            os.chmod(path, 0o600)
            with self.assertRaises(StateError):
                self.store.load(self.selector, 10000)

    def test_duplicate_json_keys_fail_closed(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            path = Path(self.store.directory) / self.store._state_filename(self.selector)
            path.write_text(
                '{"version":1,"version":1}', encoding="utf-8"
            )
            os.chmod(path, 0o600)
            with self.assertRaises(StateError):
                self.store.load(self.selector, 10000)

    def test_excessively_nested_json_fails_closed(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            path = Path(self.store.directory) / self.store._state_filename(self.selector)
            path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
            os.chmod(path, 0o600)
            with self.assertRaises(StateError):
                self.store.load(self.selector, 10000)

    def test_symlink_state_file_is_rejected(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            target = self.runtime / "outside.json"
            target.write_text("{}", encoding="utf-8")
            path = Path(self.store.directory) / self.store._state_filename(self.selector)
            path.symlink_to(target)
            with self.assertRaises(StateError):
                self.store.load(self.selector, 10000)

    def test_unsafe_state_permissions_are_rejected(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            self.store.save(RuntimeState(self.selector, 10000))
            path = Path(self.store.directory) / self.store._state_filename(self.selector)
            os.chmod(path, 0o644)
            with self.assertRaises(StateError):
                self.store.load(self.selector, 10000)

    def test_atomic_save_retries_temporary_name_collision(self):
        state = RuntimeState(self.selector, 10000, last_requested=4500)
        state_path = Path(self.store.directory) / self.store._state_filename(self.selector)
        first_token = b"\x01" * 16
        second_token = b"\x02" * 16
        collision = Path(self.store.directory) / f".{state_path.name}.{first_token.hex()}.tmp"

        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            collision.write_text("preserve existing file", encoding="utf-8")
            os.chmod(collision, 0o600)
            with patch(
                "scheduled_brightness.state.os.urandom",
                side_effect=[first_token, second_token],
            ):
                self.store.save(state)
            self.assertEqual(collision.read_text(encoding="utf-8"), "preserve existing file")
            self.assertEqual(self.store.load(self.selector, 10000), state)

    def test_atomic_replace_failure_preserves_previous_state(self):
        original = RuntimeState(self.selector, 10000, last_requested=4500)
        replacement = RuntimeState(self.selector, 10000, last_requested=4600)
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            self.store.save(original)
            with patch("scheduled_brightness.state.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(StateError):
                    self.store.save(replacement)
            self.assertEqual(self.store.load(self.selector, 10000), original)


if __name__ == "__main__":
    unittest.main()

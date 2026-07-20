from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from deploy_system.middleware import (  # noqa: E402
    _local_rebuild_cleanup_groups,
    _parse_container_records,
)


class LocalRebuildCleanupTests(unittest.TestCase):
    def test_redis_is_removed_first_and_console_is_preserved(self) -> None:
        workspace = Path(r"D:\project\new-im-project")
        compose = str(workspace / "build" / "runtime" / "compose" / "docker-compose.generated.yml")
        console_compose = str(workspace / "deploy" / "console" / "docker-compose.yml")
        output = "\n".join(
            [
                f"redis1\tsit-im-redis-1\tredis:7.2-alpine\tsit\tim-redis\t{compose}",
                f"redis2\tlocal-im-redis-private-hot-1\tredis:7.2-alpine\tlocal\tim-redis-private-hot\t{compose}",
                f"mysql1\tsit-im-mysql-1\tmysql:8.0\tsit\tim-mysql\t{compose}",
                f"console1\tim-deploy-console-deploy-console-1\tim-project/deploy-console:local\tim-deploy-console\tdeploy-console\t{console_compose}",
                "foreign1\tforeign-redis\tredis:7.2-alpine\tforeign\tredis\tD:\\other\\compose.yml",
            ]
        )

        redis, remaining = _local_rebuild_cleanup_groups(
            _parse_container_records(output),
            workspace,
            ["im-redis", "im-redis-private-hot", "im-mysql"],
        )

        self.assertEqual([record.container_id for record in redis], ["redis1", "redis2"])
        self.assertEqual([record.container_id for record in remaining], ["mysql1"])

    def test_only_selected_services_are_removed_and_hot_shards_expand(self) -> None:
        workspace = Path(r"D:\project\new-im-project")
        compose = str(workspace / "build" / "runtime" / "compose" / "docker-compose.generated.yml")
        output = "\n".join(
            [
                f"redis1\tlocal-im-redis-1\tredis:7.2-alpine\tlocal\tim-redis\t{compose}",
                f"hot1\tlocal-im-redis-private-hot-1\tredis:7.2-alpine\tlocal\tim-redis-private-hot\t{compose}",
                f"hot2\tlocal-im-redis-private-hot-2\tredis:7.2-alpine\tlocal\tim-redis-private-hot-2\t{compose}",
                f"api1\tlocal-im-api-server-1\tim-api\tlocal\tim-api-server\t{compose}",
            ]
        )

        redis, remaining = _local_rebuild_cleanup_groups(
            _parse_container_records(output), workspace, ["im-redis-private-hot"]
        )

        self.assertEqual(
            [record.container_id for record in redis],
            ["hot1", "hot2"],
        )
        self.assertEqual(remaining, [])

    def test_malformed_docker_rows_are_ignored(self) -> None:
        records = _parse_container_records("bad-row\n\n")
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()

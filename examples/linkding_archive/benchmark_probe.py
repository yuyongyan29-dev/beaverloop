"""Check two independent archive outcomes from a frozen Linkding benchmark."""

import logging
import mimetypes
import os
import re
import runpy
import sys
import zipfile
import zoneinfo
from pathlib import Path
from tempfile import TemporaryDirectory

proof = Path(__file__).resolve().parent


def check(scratch, mode):
    vendor = scratch / "vendor"
    with zipfile.ZipFile(proof / "deps.zip") as dependencies:
        dependencies.extractall(vendor)
    zoneinfo.reset_tzpath([str(vendor / "tzdata/zoneinfo")])
    sys.path[:0] = [str(proof.parent), str(vendor)]

    import django
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from django.test import Client

    settings.DATABASES["default"]["NAME"] = scratch / "bookmarks.sqlite3"
    settings.HUEY["filename"] = str(scratch / "tasks.sqlite3")
    settings.ALLOWED_HOSTS = ["localhost"]
    django.setup()

    from bookmarks.models import ApiToken, Bookmark

    fixture = runpy.run_path(str(proof / "check.py"))
    try:
        fixture["seed_legacy"](connection)
        migrations = MigrationExecutor(connection)
        migrations.migrate(migrations.loader.graph.leaf_nodes())

        records = Bookmark.objects.order_by("pk")
        bookmark, other = records
        owner = get_user_model().objects.get(pk=bookmark.owner_id)
        token = ApiToken.objects.create(user=owner, name="Local benchmark")
        client = Client(HTTP_AUTHORIZATION=f"Token {token.key}", HTTP_HOST="localhost")

        def incremental_ids(archived, since):
            endpoint = "/api/bookmarks/archived/" if archived else "/api/bookmarks/"
            result = client.get(endpoint, {"modified_since": since.isoformat()})
            assert result.status_code == 200, "The incremental request did not succeed."
            return {item["id"] for item in result.json()["results"]}

        if mode == "bulk":
            fixture["verify_bulk_actions"](connection, client, owner, bookmark, other,
                                           incremental_ids, True)
        elif mode == "overlap":
            fixture["verify_overlapping_actions"](connection, client, owner, bookmark,
                                                   incremental_ids, stable=True)
        else:
            raise ValueError(f"Unknown benchmark check: {mode}")
    finally:
        connection.close()


def main(mode):
    os.environ.update(
        DJANGO_SETTINGS_MODULE="bookmarks.settings.dev",
        LD_DB_ENGINE="sqlite",
        LD_DB_OPTIONS="{}",
        LD_ENABLE_REFRESH_FAVICONS="false",
        LD_ENABLE_SNAPSHOTS="false",
    )
    logging.disable(logging.CRITICAL)
    mimetypes.knownfiles = []
    try:
        with TemporaryDirectory(prefix="beaverloop-linkding-benchmark-") as folder:
            check(Path(folder), mode)
    except AssertionError as error:
        # Keep the actual failure stable across two probes without erasing the failed condition.
        detail = re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?\+00:00", "<timestamp>", str(error))
        print("FAIL " + (detail or f"The frozen {mode} behavior assertion failed."))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))

"""Seed AniWorld-Downloader's custom download paths (role aniworld).

Run with the service's venv Python as the service user, HOME set to its state directory. Arguments: the
download root and a JSON list of {"name", "folder", "sites"} (path = root/folder). Adds missing presets and
corrects path or sites of existing ones through the app's own db module, so the schema stays upstream's. Prints {"changed": [...]} as JSON.
"""
import json
import sys

from aniworld.web import db


def main() -> int:
    root, wanted = sys.argv[1].rstrip("/"), json.loads(sys.argv[2])
    db.init_db()
    have = {row["name"]: row for row in db.get_custom_paths()}
    changed: list[str] = []
    for item in wanted:
        name, path, sites = item["name"], f"{root}/{item['folder']}", item["sites"]
        row = have.get(name)
        if row is None:
            db.add_custom_path(name, path, sites)
            changed.append(f"added {name}")
        elif row["path"] != path or row["default_sites"] != sites:
            db.update_custom_path(row["id"], path=path, default_sites=sites)
            changed.append(f"updated {name}")
    print(json.dumps({"changed": changed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

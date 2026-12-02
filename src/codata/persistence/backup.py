# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class BackupMixin:
    def backup(self, label: str = "manual") -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)[:60]
        path = self.root / (
            f"codata.sqlite.bak-{safe or 'manual'}-{stamp}-{uuid.uuid4().hex[:6]}"
        )
        target = sqlite3.connect(path)
        try:
            self._conn.backup(target)
        finally:
            target.close()
        return path

    def prune_backups(
        self,
        retention_days: int = 90,
        retention_count: int = 10,
        *,
        apply: bool = False,
    ) -> dict[str, Any]:
        files = [
            path
            for path in self.root.glob("codata.sqlite.bak-*")
            if path.is_file()
        ]
        backup_root = self.root / "backups"
        directories = (
            [path for path in backup_root.glob("codata-*") if path.is_dir()]
            if backup_root.is_dir()
            else []
        )
        paths = [*files, *directories]

        def path_bytes(path: Path) -> int:
            if path.is_file():
                return path.stat().st_size
            return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())

        stale: set[Path] = set()
        if retention_days > 0:
            cutoff = datetime.now().timestamp() - retention_days * 86400
            stale.update(path for path in paths if path.stat().st_mtime < cutoff)
        ordered = sorted(
            paths,
            key=lambda path: (path.stat().st_mtime_ns, path.name),
            reverse=True,
        )
        if retention_count > 0:
            stale.update(ordered[retention_count:])
        report: dict[str, Any] = {
            "backups": len(paths),
            "expired": len(stale),
            "bytes": sum(path_bytes(path) for path in stale),
            "deleted": 0,
            "errors": [],
        }
        if not apply:
            return report
        for path in sorted(stale):
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                report["deleted"] += 1
            except OSError as exc:
                report["errors"].append(f"{path.name}: {exc}")
        return report

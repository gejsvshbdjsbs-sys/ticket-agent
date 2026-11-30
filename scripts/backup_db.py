"""Back up the configured SQLite database without startup/migration side effects."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ticket_app import configured_database


def table_counts(db):
    tables = [row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    result = {}
    for name in tables:
        quoted = '"' + name.replace('"', '""') + '"'
        result[name] = db.execute('SELECT COUNT(*) FROM ' + quoted).fetchone()[0]
    return result


def backup_database(source, output_dir):
    import sqlite3

    source = Path(source).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError('Configured database is not a regular file')
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y%m%d_%H%M%S_%f')
    target = output_dir / f'{source.stem}_{stamp}.sqlite3'
    # Reserve a new filename; never overwrite an earlier backup.
    with target.open('xb'):
        pass
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=30)) as original:
            # Pin one read snapshot for both record counts and the backup API.
            # WAL commits are included without copying live SQLite sidecar files.
            original.execute('BEGIN')
            before = table_counts(original)
            with closing(sqlite3.connect(target)) as saved:
                original.backup(saved, pages=256, sleep=.05)
                integrity = [row[0] for row in saved.execute('PRAGMA integrity_check')]
                foreign_keys = saved.execute('PRAGMA foreign_key_check').fetchall()
                after = table_counts(saved)
            original.rollback()
        if integrity != ['ok'] or foreign_keys or before != after:
            raise RuntimeError('Backup integrity, foreign keys or snapshot record counts did not match')
        report = {'source': str(source), 'backup': str(target), 'timeZone': 'Asia/Shanghai (UTC+08:00)',
                  'integrityCheck': integrity, 'foreignKeyViolations': foreign_keys,
                  'sourceCounts': before, 'backupCounts': after, 'countsMatch': True,
                  'bytes': target.stat().st_size,
                  'sha256': hashlib.sha256(target.read_bytes()).hexdigest(), 'passed': True}
        report_path = target.with_suffix('.verification.json')
        report['verificationReport'] = str(report_path)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return report
    except Exception:
        # Only remove the file reserved by this operation, never the source.
        target.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, help='Explicit override; default uses application configuration')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'backups')
    args = parser.parse_args()
    source = configured_database(args.database).expanduser()
    if not source.is_absolute():
        source = ROOT / source
    try:
        report = backup_database(source, args.output_dir)
    except Exception as error:
        print(json.dumps({'passed': False, 'source': str(source), 'errorType': type(error).__name__,
                          'detail': str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())

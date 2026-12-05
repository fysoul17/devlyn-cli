"""Apply one recorded Claude file operation in the isolated replay container."""
import json
from pathlib import Path
import sys


def edit(path, operation, data, original):
    """Apply a successful Write/Edit with its recorded preimage as a consistency check."""
    content = path.read_bytes().decode() if path.exists() else None
    if content is not None and ('\r' in content or content.startswith('\ufeff')):
        raise ValueError('unproved file encoding or line endings')
    if original is not None and content != original:
        raise ValueError('file differs from recorded preimage')
    if operation == 'Write':
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data['content'])
    else:
        old = data['old_string']
        if old not in content or (not data.get('replace_all') and content.count(old) != 1):
            raise ValueError('edit does not identify its preimage')
        path.write_text(content.replace(old, data['new_string'], -1 if data.get('replace_all') else 1))


if __name__ == '__main__':
    operation, arguments, original = json.load(sys.stdin)
    edit(Path(arguments['file_path']), operation, arguments, original)

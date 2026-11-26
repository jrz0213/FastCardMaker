"""Pure script-library validation, safe during configuration initialization."""
import ast
import re


def validate(library):
    if not isinstance(library, dict) or len(library) > 1024:
        raise ValueError('Invalid script library')
    for name, item in library.items():
        if not re.fullmatch(r'[\w -]+\.py', name) or name == '__init__.py':
            raise ValueError('Invalid dictionary script name')
        source = item.get('source') if isinstance(item, dict) else None
        if not isinstance(source, str) or len(source) > 500000:
            raise ValueError('Invalid dictionary script')
        ast.parse(source)

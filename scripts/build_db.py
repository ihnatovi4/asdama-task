"""Обёртка совместимости: реализация переехала в app/build_db.py,
единая точка входа — `python -m app build-db`. Работают оба варианта:
  python -m app build-db [дампы] [флаги]
  python3 scripts/build_db.py [дампы] [флаги]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.build_db import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())

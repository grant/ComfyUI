## Run migrations

Migrations run **automatically** when you start ComfyUI (`python main.py`). The server calls `init_db()` at startup and upgrades the database to the latest revision if needed.

To run migrations manually (e.g. without starting the full server), from the ComfyUI project root:

```bash
alembic -c alembic.ini upgrade head
```

This uses the `sqlalchemy.url` in `alembic.ini` (default `sqlite:///user/comfyui.db`). The server uses `--database-url` at runtime, so if you use a custom DB path, run the server at least once so `init_db()` applies migrations to that DB.

## Generate new revision

1. Update models in `/app/database/models.py`
2. Run `alembic revision --autogenerate -m "{your message}"`

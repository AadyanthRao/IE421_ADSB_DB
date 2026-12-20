# db/ — PostgreSQL

Optional. The analysis reads the Parquet tables directly; the database is for
SQL access to the same data.

| File | What it does |
|---|---|
| `schema.sql` | The normalized schema. |
| `migrations/` | Numbered changes to the schema, applied by `migrate.py`. |
| `migrate.py` | Creates or upgrades the schema. |
| `load_parquet.py` | Loads a converter output folder. Safe to re-run; `--replace` and `--dry-run` are available. |
| `post_load.sql` | Indexes and summaries built after a bulk load. |
| `queries.sql` | Example queries. |

```bash
createdb adsb
python3 db/load_parquet.py out/ --init --dsn postgresql:///adsb
psql adsb -f db/queries.sql
```

The address comes from `--dsn` or the `ADSB_DSN` variable (see `.env.example`).
Details: [docs/database.md](../docs/database.md).

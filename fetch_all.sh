#!/bin/bash
# エネルギーカテゴリ 6ユーザー × 7日分 を範囲指定で一括取得
set -e

DB="data/energy.db"

echo "=== 7日間一括取得: 2026-07-15 〜 2026-07-22 ==="
python3 main.py \
  --category エネルギー \
  --since 2026-07-15 --until 2026-07-22 \
  --include-rts \
  --to-db "$DB"

echo ""
echo "========== 完了 =========="
python3 -c "
import sys; sys.path.insert(0, '.')
from lib.db import Database
db = Database('$DB')
print(f'総ツイート数: {db.count()}')
from collections import Counter
rows = db.conn.execute('SELECT author_handle, COUNT(*) as c FROM tweets JOIN tweet_categories ON tweets.id=tweet_categories.tweet_id WHERE category=\"エネルギー\" GROUP BY author_handle ORDER BY c DESC').fetchall()
for r in rows: print(f'  @{r[\"author_handle\"]}: {r[\"c\"]}件')
rows = db.conn.execute('SELECT substr(created_at,1,10) as d, COUNT(*) as c FROM tweets JOIN tweet_categories ON tweets.id=tweet_categories.tweet_id WHERE category=\"エネルギー\" AND created_at IS NOT NULL GROUP BY d ORDER BY d').fetchall()
for r in rows: print(f'  {r[\"d\"]}: {r[\"c\"]}件')
db.close()
"

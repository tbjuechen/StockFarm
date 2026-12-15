INSERT INTO watchlist_groups(id,name,index_code,created_at,sort_order)
SELECT -5,CASE WHEN EXISTS(SELECT 1 FROM watchlist_groups WHERE name='中证800')
    THEN '中证800 · 000906' ELSE '中证800' END,'000906',unixepoch()*1000,5
WHERE NOT EXISTS(SELECT 1 FROM watchlist_groups WHERE index_code='000906');

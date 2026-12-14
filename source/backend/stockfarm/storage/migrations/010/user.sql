ALTER TABLE watchlist_groups ADD COLUMN index_code TEXT;
CREATE UNIQUE INDEX watchlist_index ON watchlist_groups(index_code);
CREATE TABLE watchlist_snapshots (
 group_id INTEGER NOT NULL REFERENCES watchlist_groups(id),
 day INTEGER NOT NULL,
 captured_at INTEGER NOT NULL,
 members TEXT NOT NULL CHECK(json_valid(members)),
 PRIMARY KEY(group_id,day)
) STRICT, WITHOUT ROWID;
INSERT INTO watchlist_groups(id,name,index_code,created_at,sort_order)
SELECT id,CASE WHEN EXISTS(SELECT 1 FROM watchlist_groups g WHERE g.name=p.title)
 THEN title || ' · ' || coalesce(code,'默认') ELSE title END,code,unixepoch()*1000,ord
FROM (SELECT 0 id,'我的自选' title,NULL code,-5 ord
 UNION ALL SELECT -1,'沪深300','000300',1
 UNION ALL SELECT -2,'中证500','000905',2
 UNION ALL SELECT -3,'中证1000','000852',3
 UNION ALL SELECT -4,'上证50','000016',4) p;

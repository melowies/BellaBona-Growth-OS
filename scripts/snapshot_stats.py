"""Print a JSON snapshot of discovery statistics straight from the database (used for before/after comparisons)."""
import json, sqlite3, sys
db = sys.argv[1]
con = sqlite3.connect(db)
q = lambda sql: con.execute(sql).fetchall()
out = {}
for cid, in q("select id from campaigns where id in (select distinct campaign_id from companies where discovery_status is not null)"):
    out[cid] = {
        "total": q(f"select count(*) from companies where campaign_id={cid} and discovery_status is not null")[0][0],
        "status": dict(q(f"select discovery_status,count(*) from companies where campaign_id={cid} and discovery_status is not null group by 1")),
        "industry": dict(q(f"select industry,count(*) from companies where campaign_id={cid} and discovery_status!='excluded' group by 1 order by 2 desc")),
    }
print(json.dumps(out, indent=1))

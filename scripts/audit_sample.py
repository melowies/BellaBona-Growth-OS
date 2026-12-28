"""Draw the 30-record audit sample (10 high-priority, 10 random, 10 questionable) for campaign 1. Fixed seed."""
import random, sqlite3
c = sqlite3.connect("file:data/growth_os.db?mode=ro", uri=True); c.row_factory = sqlite3.Row
rows = [dict(r) for r in c.execute("select * from companies where campaign_id=1 and discovery_status is not null")]
locs = {}
for r in c.execute("select * from company_locations"): locs.setdefault(r["company_id"], []).append(dict(r))
act = [r for r in rows if r["discovery_status"] != "excluded"]
random.seed(35)
high = sorted((r for r in act if r["industry_confidence"] in ("medium", "high") and r["website"]), key=lambda r: (-(r["company_wide_employee_count"] or 0), r["id"]))[:10]
used = {r["id"] for r in high}
rnd = random.sample([r for r in rows if r["id"] not in used], 10); used |= {r["id"] for r in rnd}
bad = random.sample([r for r in act if r["industry_confidence"] == "low" and r["id"] not in used], 10)
for title, group in (("HIGH", high), ("RANDOM", rnd), ("QUESTIONABLE", bad)):
    print("==", title)
    for r in group:
        l = max(locs.get(r["id"], [{}]), key=lambda x: {"confirmed":4,"address_match":3,"coordinates_only":2,"approximate":1}.get(x.get("location_confidence"), 0))
        print(f'{r["id"]}|{r["name"]}|{r["discovery_status"]}|{r["industry"]}/{r["industry_confidence"]}|emp={r["company_wide_employee_count"]}|{r["website"]}|{l.get("street")}, {l.get("postal_code")} {l.get("city")} [{l.get("location_confidence")}] nloc={len(locs.get(r["id"],[]))}|IND: {(r["industry_reason"] or "")[:150]}|ST: {(r["exclusion_reason"] or r["status_reason"] or "")[:130]}')
print("== suspected duplicates: same domain, active, different companies")
for d in c.execute("select domain,count(*) n,group_concat(name,' ; ') g from companies where campaign_id=1 and discovery_status not in ('excluded') and domain is not null group by domain having n>1 order by n desc limit 15"): print(d["domain"], d["n"], d["g"][:200])
print("active cos sharing a domain:", c.execute("select sum(n),count(*) from (select count(*) n from companies where campaign_id=1 and discovery_status!='excluded' and domain is not null group by domain having n>1)").fetchone()[:])
print("numeric/2-char names active:", [r["name"] for r in act if r["name"].replace(" ","").isdigit() or len(r["name"])<3][:30])

"""Re-run Nuremberg twice from the HTTP cache on a COPY of the database and report companies whose state changes."""
import shutil, sqlite3, sys

from sqlalchemy.orm import Session

from app.db.session import create_db_engine, create_session_factory
from app.discovery.config import load_discovery_config
from app.discovery.geo import CityResolver
from app.discovery.pipeline import Criteria
from app.discovery.runner import DiscoveryManager
from app.discovery import service
from app.db.models import Campaign
from app.db.models.discovery import DiscoveryRun
from app.main import config_for_settings
from app.settings import get_settings

src, dst = "data/growth_os.db", "data/idem_test.db"
a = sqlite3.connect(src); b = sqlite3.connect(dst); a.backup(b); a.close(); b.close()
settings = get_settings()
factory = create_session_factory(create_db_engine(f"sqlite:///{dst}"))
manager = DiscoveryManager(factory, settings, config_for_settings(settings), load_discovery_config(settings), website_enabled=False)

def snap():
    con = sqlite3.connect(dst)
    rows = con.execute("select id,name,discovery_status,exclusion_category,industry,industry_confidence from companies where campaign_id=1 and discovery_status is not null").fetchall()
    con.close()
    return {r[0]: r[1:] for r in rows}

def rerun(only=None):
    with factory() as s:
        old = s.get(DiscoveryRun, 3)
        campaign = s.get(Campaign, 1)
        city = CityResolver(s, config_for_settings(settings)).get(old.city_key, allow_lookup=False)
        run = service.create_run(s, campaign, city, Criteria.from_dict(old.criteria, manager.cfg), rerun_of_id=3)
        s.commit(); rid = run.id
    manager.start(rid, only_providers=only); manager.join(rid)

before = snap(); rerun(); one = snap(); rerun(); two = snap(); rerun(["overpass"]); three = snap()
for label, x, y in (("current -> rerun1", before, one), ("rerun1 -> rerun2", one, two), ("rerun2 -> overpass only", two, three)):
    diff = [(k, x.get(k), y[k]) for k in y if x.get(k) != y[k]]
    print(label, "changed:", len(diff), "total", len(y))
    from collections import Counter
    print(Counter((d[1][1] if d[1] else None, d[2][1], d[1][3] if d[1] else None, d[2][3]) for d in diff).most_common(12))
    for d in diff[:6]:
        print("  ", d)

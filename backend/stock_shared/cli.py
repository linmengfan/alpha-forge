import argparse
import json
import logging
from . import market,storage

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["import","project","status","repair-derived","recover","probe"])
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(message)s")
    if args.action=="import":print("Captured files",storage.capture(),flush=True)
    elif args.action=="project":
        print("Projected",storage.restore(refresh_daily=True),flush=True)
        print("Refreshed master",market.refresh_master(storage.ROOT),flush=True)
    elif args.action=="recover":print("Restored",storage.restore(),flush=True)
    elif args.action=="repair-derived":
        from app.indicators.pipeline import run_pipeline
        print("Recomputed equity rows",run_pipeline(storage.ROOT),flush=True)
    elif args.action=="probe":
        from datetime import date
        with storage.connect() as conn:
            url=market.service_url(conn)
        df=market.java_history(url,"000001.SZ",date(2026,11,4),date(2026,11,4))
        assert df.height==1
        print("Java live history probe",df.select("symbol","date","close").to_dicts(),flush=True)
    else:print(json.dumps(market.status(),default=str),flush=True)

if __name__=="__main__":main()


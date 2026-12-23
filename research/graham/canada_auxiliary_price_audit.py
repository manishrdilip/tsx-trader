"""Verify auxiliary Canadian price objects by manifest checksum."""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
import sqlite3
from independent_run import digest,write_json

def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--lab",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    vault=a.lab/"data-vault"
    with sqlite3.connect((vault/"manifest.sqlite3").as_uri()+"?mode=ro",uri=True) as c:
        files=c.execute("""select id,group_name,status,file,sha256 from files
            where (id like '%.TO' or id like '%.V' or id like '%.TO_%' or id like '%.V_%'
                   or id in ('final_exchange_session/TO','final_exchange_session/V'))
            and (group_name in ('daily_reference','daily_final_reference','final_exchange_session') or group_name like 'intraday%')
            order by id""").fetchall()
    scanned=Counter()
    failures=[]
    for record,group,state,file,sha in files:
        scanned[group,state]+=1
        if state=="saved":
            path=(vault/file).resolve()
            if not path.is_relative_to(vault.resolve()) or not path.is_file() or digest(path)!=sha:
                failures.append(record)
    write_json(a.out/"AUXILIARY_PRICE_INTEGRITY.json",dict(coverage=[dict(group=k,status=s,count=n) for (k,s),n in sorted(scanned.items())],
        saved_objects_checked=sum(n for (_,s),n in scanned.items() if s=="saved"),checksum_failures=len(failures),
        scope="Checksum only. Intraday prices do not establish corporate consideration, first public disclosure or executable quotes."))
    write_json(a.out/"LOCAL_AUXILIARY_EXCEPTIONS.json",failures)
    print("Saved auxiliary objects",sum(n for (_,s),n in scanned.items() if s=="saved"),"failures",len(failures))

if __name__=="__main__":
    main()

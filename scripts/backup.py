"""Backup consistente do banco central e de todos os bancos de empresas."""
import os
import sqlite3
from datetime import datetime

ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTANCE=os.environ.get("ELO_INSTANCE",os.path.join(ROOT,"instance"))
DEST=os.environ.get("ELO_BACKUP_DIR",os.path.join(INSTANCE,"backups"))

def backup_one(source,target):
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    src = dst = None
    completed = False
    try:
        from pathlib import Path
        src = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(target)
        src.backup(dst)
        completed = True
    finally:
        if dst is not None: dst.close()
        if src is not None: src.close()
        if not completed: os.remove(target)

def main():
    os.makedirs(DEST,mode=0o700,exist_ok=True)
    if os.name != "nt": os.chmod(DEST,0o700)
    stamp=datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = os.path.normcase(os.path.realpath(DEST))
    for root,dirs,files in os.walk(INSTANCE):
        dirs[:]=[d for d in dirs if d!="backups" and not os.path.islink(os.path.join(root,d))
                 and os.path.normcase(os.path.realpath(os.path.join(root,d))) != destination]
        for name in files:
            if name.endswith(".sqlite3") and not os.path.islink(os.path.join(root,name)):
                source=os.path.join(root,name)
                relative=os.path.relpath(source,INSTANCE).replace(os.sep,"__")
                backup_one(source,os.path.join(DEST,f"{stamp}-{relative}"))
    print(f"Backup concluído em {DEST}")

if __name__=="__main__": main()

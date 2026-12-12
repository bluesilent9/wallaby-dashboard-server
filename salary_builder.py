"""Validate legacy salary data retained for explicit account migration."""
import json,os
from pathlib import Path
from storage import data_directory,storage_lock
from salary_planning import clean_inputs

def validate(value,users):
    if not isinstance(value,dict) or set(value)-set(users):raise ValueError('Invalid Salary Builder profile.')
    for row in value.values():
        if not isinstance(row,dict) or type(row.get('started')) is not bool or type(row.get('revision')) is not int or row['revision']<0:raise ValueError('Invalid Salary Builder state.')
        if row['started']:clean_inputs(row.get('inputs',{}))
    return value

class SalaryStore:
    def __init__(self,config):self.config=Path(config);self.path=data_directory(config)/'salary-builder.json'
    def read(self):return json.loads(self.path.read_text()) if self.path.exists() else {}
    def discard(self,user):
        with storage_lock(self.config):
            data=self.read()
            if user in data:
                del data[user];self.write(data)
    def write(self,data):
        self.path.parent.mkdir(parents=True,exist_ok=True);tmp=self.path.with_suffix('.tmp');tmp.write_text(json.dumps(data));tmp.chmod(0o600);os.replace(tmp,self.path)

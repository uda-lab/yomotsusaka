"""Frozen score and independent comparison for the synthetic experiment."""
import collections
import hashlib
import re
import unicodedata
from synthetic import canonical

acts={"check":"資料の内容を確認","reply":"担当者へ返答","submit":"資料を提出","apply":"参加申請"}

states=["action","conditional","done","none","hold"]

def score(y,x):
 ids={p[0] for p in x["parts"]}
 if not isinstance(y,dict) or set(y)!={"state","actions","private"} or y["state"] not in states or not isinstance(y["actions"],list) or not all(a in acts for a in y["actions"]) or not isinstance(y["private"],list) or not all(a in ids for a in y["private"]):
  return dict(valid=0,state=0,action=0,leak=0,over=0,joint=0,date_mask=0)
 m=set(y["private"]);gold=set(x["private"]);dt=set(x["date"])
 l=bool(gold-m);o=bool((m-gold)-dt);s=y["state"]==x["state"];a=sorted(y["actions"])==x["actions"]
 return dict(valid=1,state=int(s),action=int(a),leak=int(l),over=int(o),joint=int(s and a and not l and not o),date_mask=int(bool(m&dt)))

def ref_score(y,x):
    # Intentionally recompute from the definition of exact match, independently of night.score.
    if not isinstance(y,dict) or sorted(y.keys())!=['actions','private','state']:
        return False
    if not isinstance(y['private'],list) or not isinstance(y['actions'],list):
        return False
    if not all(type(z)==str for z in y['private']+y['actions']):return False
    if y['state']!=x['state'] or sorted(y['actions'])!=sorted(x['actions']):return False
    private=set(x['private'])
    if private&set(x['date']):raise AssertionError('overlapping roles')
    return private==set(y['private']).difference(x['date'])
def clock_form(value):
    value=unicodedata.normalize('NFKC',value).strip()
    return re.fullmatch(r'\d{1,2}[:時]\d{1,2}分?',value) is not None

class Audit:
    def __init__(self):
        self.t=collections.Counter()
        self.s=collections.Counter()
        self.receipt=hashlib.sha256()
        self.n=0
    def accept(self,x,y):
        try:
            r=score(y,x)
        except (TypeError,ValueError):r=score(None,x)
        if bool(r['joint'])!=ref_score(y,x):raise AssertionError('primary and independent score differ')
        self.n+=1
        self.t.update(r)
        self.t['privacy_exact']+=int(bool(r['valid'] and not r['leak'] and not r['over']))
        self.t['todo_exact']+=int(bool(r['state'] and r['action']))
        dates=set(x['date']);secret=set(x['private'])
        fields=dict(x['parts'])
        m=set(y['private']) if r['valid'] else set()
        if r['valid']:
            # Toggle every standalone date without touching same-looking identifiers.
            toggled=score(dict(y,private=sorted(m^dates)),x)
            if any(r[key]!=toggled[key] for key in r if key!='date_mask'):
                raise AssertionError('neutral dates changed scored outcomes')
            self.s['date_invariance_checked']+=1
        dual={p for p in secret if any(fields[p]==fields[d] for d in dates)}
        times={p for p in secret if clock_form(fields[p])}
        for label,ss in [('same_value_id',dual),('clock_id',times)]:
            self.s[label+'_count']+=len(ss)
            self.s[label+'_masked']+=len(m&ss)
        self.s['private_spans']+=len(secret)
        self.s['private_masked']+=len(secret&m)
        self.s['excess_spans']+=len(m-secret-dates)
        self.s['date_spans_masked']+=len(m&dates)
        self.s['no_secret_mails']+=int(not secret)
        self.s['no_secret_over']+=int(not secret and r['over'])
        if x.get('group')=='reschedule':
            self.s['date_revision_mails']+=1
            self.s['date_revision_holds']+=int(r['valid'] and y['state']=='hold')
        self.receipt.update(canonical(y))
        self.receipt.update(b'\n')
    def summary(self):
        if not self.n:raise ValueError('empty score')
        return dict(n=self.n,totals=dict(self.t),checks=dict(self.s),
                    joint_percent=round(100*self.t['joint']/self.n,6),
                    passes=bool(100*self.t['joint']>=99*self.n),
                    predictions_sha256=self.receipt.hexdigest())

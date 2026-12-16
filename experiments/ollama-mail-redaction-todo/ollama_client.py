"""Fixed local Ollama client; no cloud endpoint or credentials."""
import collections
import http.client
import json
import time

from synthetic import canonical, digest

MODEL = 'gemma4:26b'
DIGEST = '5571076f3d70050487b26b341705799e0ab29b808164f90d20d4cf84f699d251'
THINK = False
OPTS = {'temperature': 0, 'seed': 19, 'num_ctx': 8192, 'num_predict': 3000}

class Local:
    def __init__(self,limit=10800):
        self.stop=time.monotonic()+limit
        self.model=MODEL
        self.think=THINK
        self.opts=OPTS
        self.stats=collections.Counter()
        self.trace=[]
        tags=self.call('/api/tags',None,5)
        if not any(x['name']==MODEL and x['digest']==DIGEST for x in tags['models']):
            raise RuntimeError('designated local model missing or changed')
    def call(self,path,payload=None,timeout=240):
        assert path in ('/api/tags','/api/chat')
        budget=self.stop-time.monotonic()
        if budget<=0:raise TimeoutError('session budget exceeded')
        conn=http.client.HTTPConnection('127.0.0.1',11434,timeout=min(timeout,budget))
        try:
            body=canonical(payload) if payload is not None else None
            conn.request('POST' if body else 'GET',path,body,{'Content-Type':'application/json'})
            r=conn.getresponse()
            if r.status!=200:raise RuntimeError('Ollama HTTP '+str(r.status))
            return json.loads(r.read())
        finally:conn.close()
    def ask(self,prompt,schema,visible):
        payload=dict(model=self.model,format=schema,stream=False,keep_alive='3m',options=self.opts,
                     messages=[dict(role='system',content=prompt),dict(role='user',content=canonical(visible).decode())])
        if self.think is not None:payload['think']=self.think
        start=time.monotonic()
        r=self.call('/api/chat',payload)
        stats={k:r.get(k,0) for k in ('eval_count','prompt_eval_count','total_duration')}
        self.stats.update(stats);self.stats['calls']+=1
        content=r['message']['content']
        self.trace.append(dict(request_sha=digest(payload),response_sha=digest(content.encode()),**stats,
                               done_reason=r.get('done_reason'),elapsed=round(time.monotonic()-start,3)))
        try:return json.loads(content)
        except ValueError:
            return {}

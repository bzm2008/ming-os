"""In-memory fake remote for installed broker QA; no DNS or connection creation."""
from contextlib import asynccontextmanager
import base64
import json
import time

DEVICE='/api/ming-agent/auth/device'
CHAT='/api/dev-api/software-auto/v1/chat/completions'
CODE='ming-qa-device'
USERNAME='ming-qa-offline'
ANSWER='Scallion QA: local fixture answer.'


def synthetic_token(expires):
    claim=base64.urlsafe_b64encode(json.dumps({'exp':expires}).encode()).decode().rstrip('=')
    return 'eyJhbGciOiJIUzI1NiJ9.'+claim+'.fixture-signature'


class TestKeyring:
    """No production keyring is loaded. Password or token never written to disk."""
    def __init__(self):
        self.entry=None

    async def lookup(self):
        return self.entry

    async def store(self,value):
        self.entry=dict(value)

    async def clear(self):
        self.entry=None


class Body:
    def __init__(self,data):
        self.data=data

    async def iter_chunked(self,size):
        for i in range(0,len(self.data),size):
            yield self.data[i:i+size]

    def __aiter__(self):
        return self.iter_any()

    async def iter_any(self):
        # Deliberately split events, including the completion sentinel.
        async for part in self.iter_chunked(13):
            yield part


class Response:
    def __init__(self,data,content_type='application/json'):
        self.status=200
        self.content_type=content_type
        self.content=Body(data if isinstance(data,bytes) else json.dumps(data).encode())


class FakeUpstream:
    def __init__(self):
        self.logins=0
        self.polls=0
        self.chats=[]
        self.token=synthetic_token(time.time()+3600)

    @asynccontextmanager
    async def request(self, _client, method, path, **opts):
        headers=opts['headers']
        if not path.startswith('/') or '://' in path:
            raise ValueError('Unexpected fixture path; no network allowed')
        if (method,path)==('POST',DEVICE):
            self.logins+=1
            assert not headers.get('Authorization')
            yield Response({'deviceCode':CODE,'userCode':'QA-417',
                            'verificationUrl':'https://sca-hub.cn/ming-qa-offline-no-navigation',
                            'expiresIn':90,'interval':1})
        elif (method,path)==('GET',DEVICE+'/'+CODE):
            self.polls+=1
            assert not headers.get('Authorization')
            status={'status':'approved','token':self.token,'user':{'username':USERNAME}}
            yield Response(status)
        elif (method,path)==('POST',CHAT):
            if headers.get('Authorization')!='Bearer '+self.token:
                raise ValueError('Unexpected synthetic credential')
            body=opts['json']
            text=body['messages'][-1]['content']
            if text not in ('qa-browser','qa-papyrus','qa-ming-agent'):
                raise ValueError('Unexpected prompt in fake service')
            self.chats.append(text)
            if body.get('stream'):
                event={'choices':[{'delta':{'content':ANSWER}}]}
                data=('data: '+json.dumps(event)+'\n\ndata: [DONE]\n\n').encode()
                yield Response(data,'text/event-stream')
            else:
                yield Response({'choices':[{'message':{'content':ANSWER}}]})
        else:
            raise ValueError('Unexpected mock route: no requests leave the fixture')

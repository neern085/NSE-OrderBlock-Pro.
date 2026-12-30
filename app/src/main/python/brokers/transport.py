"""Documented requests client shared by REST and OAuth; no hidden write retries."""
import io,threading
from urllib.error import HTTPError,URLError
import requests

USER_AGENT='KeyLevel-Pattern-Pro/1.0.3 (+local research dashboard)'

class HttpTransport:
    def __init__(self,session=None):
        self.session=session or requests.Session()
        self.lock=threading.Lock()
        # requests defaults to no automatic retries; retry policy lives in the gateway.
    def __call__(self,req,timeout=25):
        try:
            headers=dict(req.header_items())
            if not any(key.lower()=='user-agent' for key in headers):headers['User-Agent']=USER_AGENT
            with self.lock:
                response=self.session.request(req.get_method(),req.full_url,headers=headers,data=req.data,timeout=(min(8,timeout),timeout),allow_redirects=False)
                try:
                    if not 200<=response.status_code<300:
                        raise HTTPError(req.full_url,response.status_code,'Upstox HTTP response',response.headers,io.BytesIO(response.content[:65536]))
                    return io.BytesIO(response.content)
                finally: response.close()
        except requests.RequestException:
            # Request exceptions can contain request details; expose only a safe reason.
            raise URLError('Upstox network request failed') from None
    def close(self): self.session.close()

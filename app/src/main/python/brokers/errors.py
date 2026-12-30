"""Bounded provider diagnostics; distinguish access denials from gateway outages."""
import json,os

DENIAL_CODES={'1005','1006','1007','1008','1009','1010','1011','1012','1020','1106','1107','1108','1109'}
DENIAL_NAMES={'browser_signature_banned','access_denied','ip_banned','country_banned','firewall_rule_blocked','request_signature_denied'}

def normalized_saved_details(details):
    details=dict(details or {})
    # Older builds latched every Cloudflare response, including ordinary 504s.
    # Retain true 1xxx denials; allow a new read probe for unproven 5xx outages.
    code=str(details.get('code',''));status=details.get('http_status')
    if details.get('blocked') and details.get('failure_kind')!='access_denied' and code not in DENIAL_CODES and str(details.get('error_name','')).lower() not in DENIAL_NAMES and (code.startswith('5') or type(status) is int and status>=500):
        details.update(blocked=False,failure_kind='gateway_timeout' if code in ('502','504') or status in (502,504) else 'upstream_unavailable',recovered_legacy_classification=True)
    return details

def http_error(exc,extra_secrets=()):
    def header(name):return next((str(v) for k,v in (getattr(exc,'headers',None) or {}).items() if k.lower()==name.lower()),'')
    try:payload=json.loads(exc.read(65536).decode('utf-8',errors='replace'))
    except (ValueError,AttributeError):payload={}
    if not isinstance(payload,dict):payload={}
    details={'http_status':exc.code,'blocked':False}
    code=str(payload.get('error_code',''));name=str(payload.get('error_name','')).lower()
    is_cloudflare=bool(payload.get('cloudflare_error') or code in DENIAL_CODES or header('cf-ray') or 'cloudflare' in header('server').lower())
    if is_cloudflare:
        code=code or str(exc.code)
        denial=code in DENIAL_CODES or name in DENIAL_NAMES
        kind='access_denied' if denial else 'rate_limited' if code=='1015' or exc.code==429 else 'gateway_timeout' if exc.code in (502,504) or code in ('502','504') else 'upstream_unavailable' if exc.code>=500 else 'provider_error'
        details.update(provider='Cloudflare',code=code[:80],error_name=name[:80],ray_id=str(payload.get('ray_id') or header('cf-ray'))[:80],blocked=denial,failure_kind=kind)
        message=(f'Upstox API access denied by Cloudflare {code} (HTTP {exc.code}). Contact Upstox support for access review.' if denial else f'Upstox gateway timeout via Cloudflare (HTTP {exc.code}); read requests may be retried.' if kind=='gateway_timeout' else f'Upstox rate limited via Cloudflare (HTTP {exc.code}).' if kind=='rate_limited' else f'Upstox Cloudflare response {code} (HTTP {exc.code}); access denial not established.')
        if name:message+=' Provider reason: '+name[:80]+'.'
        if details['ray_id']:message+=' Request ID: '+details['ray_id']
    else:
        errors=payload.get('errors') or [];item=errors[0] if errors and isinstance(errors[0],dict) else {}
        api_code=item.get('errorCode') or item.get('error_code');reason=item.get('message')
        if api_code:details['code']=str(api_code)[:80]
        defaults={401:'Token expired or invalid; sign in to Upstox again',403:'API access denied by Upstox',429:'Rate limited by Upstox',502:'Upstox gateway unavailable',504:'Upstox gateway timeout'}
        message=f'Upstox HTTP {exc.code}: '+(str(reason)[:300] if reason else defaults.get(exc.code,'Request failed'))
        if api_code=='UDAPI1149':message='Expired option data requires an Upstox Plus subscription (UDAPI1149)'
        elif api_code:message+=' ('+str(api_code)[:80]+')'
        details['failure_kind']='authentication' if exc.code==401 else 'rate_limited' if exc.code==429 else 'gateway_timeout' if exc.code in (502,504) else 'upstream_unavailable' if exc.code>=500 else 'provider_error'
    secrets=tuple(extra_secrets)+tuple(os.getenv(k,'') for k in ('UPSTOX_ACCESS_TOKEN','UPSTOX_ANALYTICS_TOKEN','UPSTOX_API_KEY','UPSTOX_API_SECRET'))
    for secret in secrets:
        if secret:
            message=message.replace(secret,'[REDACTED]')
            details={k:v.replace(secret,'[REDACTED]') if isinstance(v,str) else v for k,v in details.items()}
    return message,details

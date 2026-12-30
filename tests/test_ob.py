import sys; sys.path.insert(0,'app/src/main/python')
from core import orderblock as ob
import main, scanner, json, tempfile, urllib.request as u
c=[(i,100,101,99,100,10) for i in range(25)]+[(25,100,101,98,99,10),(26,99,106,99,105,50),(27,105,105,100.5,104,10),(28,100.8,103,100,102.5,10)]
z=ob.find_zone(c); assert z and z['side']==1 and (z['low'],z['high'])==(98,101)
p=ob.plan(c,z,1000); assert p['status']=='SIGNAL' and p['stop']<98<p['entry']<p['target']
port=main.start(tempfile.mkdtemp())
assert 'OrderBlock' in u.urlopen(f'http://127.0.0.1:{port}/').read().decode()
print('OK',p)

# full scan with a fake broker
import time
from datetime import datetime
class Fake:
    access_blocked=False; health={'state':'healthy'}
    def __init__(s,*a,**k): pass
    def instruments(s): return [{'segment':'NSE_EQ','instrument_type':'EQ','instrument_key':'k','trading_symbol':'SBIN'},
        {'segment':'NSE_FO','underlying_type':'EQUITY','instrument_type':'FUT','underlying_key':'k','instrument_key':'f','expiry':4102444800000,'lot_size':750}]
    def history(s,*a,**k): return [(int(time.time())-86400*(60-i),)+x[1:] for i,x in enumerate(c[:1]*20+c)]
scanner.Upstox=Fake; sc=scanner.Scanner(); sc.run('t','swing',1000)
assert sc.state['rows'] and sc.state['sectors'][0][0]=='Bank', sc.state
print('scan OK', sc.state['msg'])

t=[(i,100,101,99,100,10) for i in range(25)]+[(25,100,101,98,99,10),(26,99,106,99,105,50),(27,105,105,103,104,10),(28,100.8,103,100,102.5,10),(29,102.5,104,102,103,10),(30,103,115,102,114,10),(31,114,115,113,114,10)]
r=ob.backtest(t,False,lambda x:0); assert len(r)==1 and 1.9<r[0]<2, r
print('backtest OK',r)

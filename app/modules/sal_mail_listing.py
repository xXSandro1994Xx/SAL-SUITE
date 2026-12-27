"""Bounded IMAP listing, shared by webmail and API."""
from fastapi import HTTPException

def listing(client, page=1, query='', filter_by='all'):
    if not 1 <= page <= 100000 or filter_by not in ('all','unread','important') or len(query)>200 or not query.isascii() or any(ord(c)<32 or ord(c)==127 for c in query):
        raise HTTPException(422,'Ungültige Suche (ASCII, maximal 200 Zeichen)')
    criteria=[{'all':'ALL','unread':'UNSEEN','important':'FLAGGED'}[filter_by]]
    if query:
        quoted='"'+query.replace('\\','\\\\').replace('"','\\"')+'"'
        criteria.extend(['OR','SUBJECT',quoted,'FROM',quoted])
    status, rows=client.uid('search',None,*criteria)
    if status!='OK' or not rows: raise HTTPException(502,'Suche fehlgeschlagen')
    ids=[x for x in (rows[0] or b'').split() if x.isdigit()]
    ids.sort(key=int,reverse=True)
    return ids[(page-1)*50:page*50],len(ids)

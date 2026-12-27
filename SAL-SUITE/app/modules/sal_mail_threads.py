"""Conservative message-ID based grouping and reply helpers."""
import re
from email.utils import getaddresses
ID=re.compile(r'<[^<>\s\x00-\x1f\x7f]{1,250}>')
def ids(value):
    return ID.findall(str(value or ''))[:40]
def reply_headers(msg):
    parent=ids(msg.get('Message-ID'))[:1]
    refs=ids(msg.get('References')) or ids(msg.get('In-Reply-To'))
    return ' '.join(parent), ' '.join(list(dict.fromkeys(refs+parent))[-20:])
def recipients(msg,address,all_recipients=False):
    seen={address.casefold()}
    def collect(headers):
        result=[]
        for _,a in getaddresses([str(h or '') for h in headers]):
            if a and a.casefold() not in seen:
                seen.add(a.casefold()); result.append(a)
        return result
    to=collect([msg.get('Reply-To') or msg.get('From')])
    cc=[]
    if all_recipients:
        to+=collect([msg.get('To')]); cc=collect([msg.get('Cc')])
    return ', '.join(to), ', '.join(cc)
def subject(value,prefix):
    value=str(value or '')
    return value if value.lower().startswith(prefix.strip().lower()) else prefix+value

def groups(rows):
    clusters=[]
    for uid,msg,marker in rows:
        keys=set(ids(msg.get('Message-ID'))+ids(msg.get('References'))+ids(msg.get('In-Reply-To')))
        matches=[c for c in clusters if keys & c[0]]
        if matches:
            first=matches[0]; first[0].update(keys); first[1].append((uid,msg,marker))
            for other in matches[1:]:
                first[0].update(other[0]); first[1].extend(other[1]); clusters.remove(other)
        else: clusters.append((keys,[(uid,msg,marker)]))
    return [c[1] for c in clusters]

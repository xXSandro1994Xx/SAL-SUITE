"""Additional public website themes; no overrides for existing sites."""
THEMES = {
    "sandro-it": ("Sandro Salvatore · Systemtechnik", "IT-Systemelektroniker", """
:root{--accent:#70f5db;--bg:#061720;--surface:#102b38;--text:#e5f6ff;--muted:#bad3dc;--line:#295467}
body{background:linear-gradient(90deg,#387b8c20 1px,transparent 1px),linear-gradient(#387b8c20 1px,transparent 1px),radial-gradient(ellipse at 75% 15%,#12465a,transparent 55%),var(--bg);background-size:38px 38px,38px 38px,auto,auto}
.brand,.eyebrow,.site-nav nav a{font-family:ui-monospace,monospace}
.brand:before{content:">_";color:var(--accent)}
.hero{border-bottom:1px solid var(--accent)}
.hero .cover{aspect-ratio:1;border-radius:4px;background:linear-gradient(140deg,#195365,#05131e);outline:1px solid #6be5de;outline-offset:9px}
.hero .cover span{font-family:monospace}
.hero .button{border-radius:3px;box-shadow:4px 4px #218d93}
.section h2:before{content:"// ";color:var(--accent)}
"""),
    "empathic-leon": ("Empathic Leon · Polarlicht", "Empathic Leon · Musik", """
:root{--accent:#8ff6ff;--bg:#0e0920;--surface:#251e46;--line:#a899fe50;--muted:#dacff8}
body{background:radial-gradient(ellipse at 90% 8%,#126077,transparent 44%),radial-gradient(ellipse at 12% 48%,#562974,transparent 54%),var(--bg)}
.hero{position:relative;isolation:isolate}
.hero:before{content:"";position:absolute;inset:10% 0;z-index:-1;background:repeating-radial-gradient(ellipse at 68% 50%,transparent 0 16px,#c6faff20 17px 18px);mask-image:linear-gradient(90deg,transparent,#000)}
.hero .cover{border-radius:50% 50% 18px 18px;background:linear-gradient(140deg,#8571db,#123648);box-shadow:0 12px 76px #72dfff55}
.hero h1{background:linear-gradient(120deg,#fff,#aef5ff,#efbaff);background-clip:text;color:transparent;font-weight:650}
.site-nav nav a,.hero .button{border-radius:50px}
.hero .button{background:linear-gradient(120deg,#90f9ff,#e6aafa)}
"""),
    "schlager-fuerst": ("Schlager Fürst · Goldene Bühne", "Schlager", """
:root{--accent:#ffdb8d;--bg:#260819;--surface:#43152a;--text:#fff8e9;--line:#ffd78955;--muted:#edced0}
body{background:radial-gradient(ellipse at 50% 0,#90374c,transparent 56%),repeating-linear-gradient(90deg,#ffffff06,transparent 46px,#0001 82px),var(--bg)}
.brand,h1,h2,.hero .cover span{font-family:Georgia,serif;font-weight:normal}
.brand:before{content:"♛";font-size:1.75rem;color:var(--accent)}
.site-nav{border-bottom:3px double var(--accent)}
.hero .cover{border-radius:48% 48% 8px 8px;border:5px double var(--accent);background:linear-gradient(125deg,#aa4457,#421329)}
.hero h1{color:#ffebbb;text-shadow:0 4px 22px #210309}
.hero .button{border-radius:28px;background:linear-gradient(#fff4c9,#edb859)}
.section{border-top:3px double var(--line)}
"""),
    "cipher-nox": ("Cipher Nox · Underground", "Underground Rap", """
:root{--accent:#c5ff30;--text:#f2f1e9;--bg:#0c0d0e;--surface:#1c1e1e;--line:#525650;--muted:#cecec8}
body{background:repeating-linear-gradient(123deg,#ffffff04 0 1px,transparent 1px 5px),linear-gradient(155deg,#242625,#090a0b 60%)}
.brand,.hero h1,.section h2,.site-nav nav a,.hero .button{font-family:Impact,'Arial Black',sans-serif;text-transform:uppercase;font-weight:950}
.hero h1{transform:skewY(-4deg);text-shadow:3px 4px #596329}
.hero .cover{border-radius:0;border:5px solid #e8e6db;background:#141612;box-shadow:10px 10px var(--accent);transform:rotate(2deg)}
.hero .cover img{filter:grayscale(1) contrast(1.2)}
.hero .cover span{font:bold 7rem monospace}
.hero .button,.site-nav nav a{border-radius:0}
.eyebrow{font-family:monospace}
.site-nav{border-bottom:4px solid var(--accent)}
.section{border-top:6px dashed var(--line)}
""")
}


def options(current):
    return "".join(f'<option value="{key}" {"selected" if key == current else ""}>{name}</option>'
                   for key,(name,_,_) in THEMES.items())


def previews(current):
    from html import escape
    choices = {"standard":("Standard","Künstler",""), **THEMES}
    cards = []
    for key,(title,label,css) in choices.items():
        doc = """<style>:root{--accent:#f9b38e;--text:#fff8f2}body{background:#241932;color:var(--text);font:13px system-ui;margin:0;padding:16px}
        .hero{display:flex;align-items:center;justify-content:space-between;gap:6px}.cover{margin:0;width:30%;height:78px;background:#42314d;display:grid;place-items:center}
        .cover span,.hero .cover span{font-size:26px!important}.eyebrow{color:var(--accent);font-size:10px}h1{font-size:19px}.button{background:var(--accent);color:black;padding:4px 8px}""" + css + "</style>"
        doc += f'<div class="hero"><div><div class="eyebrow">{label}</div><h1>{title.split(" · ")[0]}</h1><span class="button">Kontakt</span></div><div class="cover"><span>♫</span></div></div>'
        checked = "checked" if key == (current or "standard") else ""
        cards.append(f'<label style="cursor:pointer"><input type="radio" name="website_theme" value="{key}" {checked}> {title}<iframe sandbox title="{title}" style="width:100%;height:130px;border:0;border-radius:10px;pointer-events:none" srcdoc="{escape(doc,quote=True)}"></iframe></label>')
    return '<fieldset style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr));gap:14px"><legend>Website-Design</legend>'+''.join(cards)+'</fieldset>'

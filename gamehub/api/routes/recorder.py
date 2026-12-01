"""GET /record/{slug} — the admin's in-browser game recorder page.

This is the fix for the core problem: Playwright/Chromium running
headless on the server cannot show its window on the admin's phone, so
the admin can never actually play the game to record it.

Instead, this page is opened as a Telegram Mini App directly on the
admin's own device. It iframes the real game (served from /games/{slug},
same origin), captures the game's <canvas> via captureStream(), and lets
the admin record their own gameplay with on-screen YOZISH/TO'XTATISH
buttons. The recorded WEBM is uploaded to /api/recording/upload, where
the bot picks it up and converts it to MP4 with ffmpeg (unchanged).
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()


def _safe_slug(slug: str) -> bool:
    return bool(slug) and all(c.isalnum() or c in "-_" for c in slug)


_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="uz">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>Video yozish</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  html, body {{
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: #0f1220; color: #fff; font-family: 'Segoe UI', Tahoma, Arial, sans-serif;
    overflow: hidden;
  }}
  #frameWrap {{
    position: absolute; top: 0; left: 0; right: 0; bottom: 84px;
    display: flex; align-items: center; justify-content: center;
    background: #000; overflow: hidden;
  }}
  /* The iframe's INTRINSIC size is fixed at exactly 640x360 (the same
     resolution the final MP4 is encoded at). This makes the game's own
     resize() logic lay out its canvas at a true 16:9 frame, so the
     recording fills the whole 640x360 video with no black bars.
     It is then visually enlarged with a CSS transform (scale) to stay
     comfortably tappable on the admin's phone — the transform is purely
     cosmetic and does not change the iframe's internal viewport size,
     so captureStream() still records the untransformed 640x360 pixels. */
  iframe {{
    width: 640px; height: 360px; border: 0; background: #000;
    transform-origin: center center; flex-shrink: 0;
  }}
  #bar {{
    position: absolute; left: 0; right: 0; bottom: 0; height: 84px;
    display: flex; align-items: center; justify-content: center; gap: 10px;
    background: #171a2b; box-shadow: 0 -2px 10px rgba(0,0,0,.4);
    padding: 0 12px; box-sizing: border-box;
  }}
  button {{
    flex: 1; max-width: 220px; height: 52px; border: 0; border-radius: 12px;
    font-size: 15px; font-weight: 600; color: #fff; cursor: pointer;
  }}
  #btnRecord {{ background: #e94560; }}
  #btnStop {{ background: #444a63; }}
  #btnStop:disabled, #btnRecord:disabled {{ opacity: .4; cursor: default; }}
  #status {{
    position: absolute; top: 8px; left: 8px; right: 8px;
    text-align: center; font-size: 13px; color: #ffd76b;
    background: rgba(0,0,0,.55); border-radius: 8px; padding: 6px 10px;
    z-index: 5; pointer-events: none;
  }}
  #dot {{
    display: none; position: absolute; top: 14px; right: 14px;
    width: 12px; height: 12px; border-radius: 50%; background: #ff3b30;
    animation: blink 1s infinite; z-index: 6;
  }}
  @keyframes blink {{ 50% {{ opacity: .2; }} }}
</style>
</head>
<body>
<div id="status">O'yin yuklanmoqda...</div>
<div id="dot"></div>
<div id="frameWrap">
  <iframe id="gameFrame" src="/games/{slug}"></iframe>
</div>
<div id="bar">
  <button id="btnRecord" disabled>🎥 YOZISH</button>
  <button id="btnStop" disabled>⏹ TO'XTATISH</button>
</div>
<script>
'use strict';

var tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
if (tg) {{ try {{ tg.ready(); tg.expand(); }} catch (e) {{}} }}

var TOKEN = {token!r};
var statusEl = document.getElementById('status');
var dotEl = document.getElementById('dot');
var btnRecord = document.getElementById('btnRecord');
var btnStop = document.getElementById('btnStop');
var frame = document.getElementById('gameFrame');
var frameWrap = document.getElementById('frameWrap');

var RECORD_W = 640;
var RECORD_H = 360;
var domMode = false;      // true when the game has no <canvas> (pure HTML/CSS game)
var mirrorCanvas = null;
var mirrorActive = false;

/* Scale the (fixed 640x360) iframe up visually to fill the available
   space on the admin's phone, without changing its real internal
   viewport — that stays exactly 640x360 so the recording is pixel-exact,
   with no extra padding around the game. */
function fitFrame() {{
  var availW = frameWrap.clientWidth;
  var availH = frameWrap.clientHeight;
  var scale = Math.min(availW / RECORD_W, availH / RECORD_H);
  frame.style.transform = 'scale(' + scale + ')';
}}

fitFrame();
window.addEventListener('resize', fitFrame);
window.addEventListener('orientationchange', fitFrame);

var stream = null;
var recorder = null;
var chunks = [];
var lastBlob = null;

function setStatus(text) {{ statusEl.textContent = text; }}

function findCanvas() {{
  try {{
    var doc = frame.contentDocument || frame.contentWindow.document;
    return doc.querySelector('canvas');
  }} catch (e) {{
    return null;
  }}
}}

function enterDomMode() {{
  /* Pure HTML/CSS games (no <canvas>) cannot use captureStream(), and
     getDisplayMedia() does not exist inside Telegram's Android WebView.
     Instead we mirror the game's DOM into an offscreen canvas (see
     snapshotDom) and record THAT. These games are usually portrait, so the
     frame switches to 360x640. */
  domMode = true;
  RECORD_W = 360;
  RECORD_H = 640;
  frame.style.width = RECORD_W + 'px';
  frame.style.height = RECORD_H + 'px';
  fitFrame();
  setStatus('✅ Tayyor — 🎥 YOZISH tugmasini bosing');
  btnRecord.disabled = false;
}}

function waitForCanvas(triesLeft) {{
  var canvas = findCanvas();
  if (canvas) {{
    setStatus('✅ Tayyor — 🎥 YOZISH tugmasini bosing');
    btnRecord.disabled = false;
    return;
  }}
  if (triesLeft <= 0) {{
    enterDomMode();
    return;
  }}
  setTimeout(function () {{ waitForCanvas(triesLeft - 1); }}, 300);
}}

frame.addEventListener('load', function () {{
  waitForCanvas(10);
}});

/* ---- DOM -> canvas mirror (for games without a <canvas>) ---------------
   Serialises the iframe's document into an SVG <foreignObject>, draws it
   onto an offscreen canvas ~10x/second, and the canvas is what gets
   recorded. The game is self-contained (inline CSS), so this renders it
   faithfully. Scripts are stripped from the copy. */
var MIRROR_SCALE = 1.5;
var MIRROR_FPS = 10;

function snapshotDom() {{
  return new Promise(function (resolve) {{
    try {{
      var doc = frame.contentDocument;
      var clone = doc.documentElement.cloneNode(true);
      var scripts = clone.querySelectorAll('script, link, iframe');
      for (var i = 0; i < scripts.length; i++) scripts[i].parentNode.removeChild(scripts[i]);
      /* The copy is re-rendered from scratch every frame, so CSS animations
         would restart at t=0 each time (e.g. fadeIn => opacity 0 => blank
         video). Freeze them in their final state. */
      var fix = doc.createElement('style');
      fix.textContent = '*,*::before,*::after{{animation:none!important;transition:none!important;}}';
      clone.querySelector('head').appendChild(fix);
      var xml = new XMLSerializer().serializeToString(clone);
      var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + RECORD_W + '" height="' + RECORD_H + '">'
              + '<foreignObject x="0" y="0" width="100%" height="100%">' + xml + '</foreignObject></svg>';
      var img = new Image();
      img.onload = function () {{
        try {{
          var ctx = mirrorCanvas.getContext('2d');
          ctx.fillStyle = '#000';
          ctx.fillRect(0, 0, mirrorCanvas.width, mirrorCanvas.height);
          ctx.drawImage(img, 0, 0, mirrorCanvas.width, mirrorCanvas.height);
        }} catch (e) {{}}
        resolve(true);
      }};
      img.onerror = function () {{ resolve(false); }};
      img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    }} catch (e) {{
      resolve(false);
    }}
  }});
}}

async function mirrorLoop() {{
  while (mirrorActive) {{
    var t0 = Date.now();
    await snapshotDom();
    var wait = Math.max(0, 1000 / MIRROR_FPS - (Date.now() - t0));
    await new Promise(function (r) {{ setTimeout(r, wait); }});
  }}
}}

function pickMimeType() {{
  var options = [
    'video/webm;codecs=vp9',
    'video/webm;codecs=vp8',
    'video/webm'
  ];
  for (var i = 0; i < options.length; i++) {{
    if (window.MediaRecorder && MediaRecorder.isTypeSupported(options[i])) {{
      return options[i];
    }}
  }}
  return '';
}}

async function startRecording() {{
  btnRecord.disabled = true;
  setStatus('⏳ Tayyorlanmoqda...');

  var canvas = findCanvas();

  try {{
    if (domMode) {{
      mirrorCanvas = document.createElement('canvas');
      mirrorCanvas.width = Math.round(RECORD_W * MIRROR_SCALE);
      mirrorCanvas.height = Math.round(RECORD_H * MIRROR_SCALE);
      if (!mirrorCanvas.captureStream) {{
        throw new Error('Bu qurilmada video yozish qo\\'llab-quvvatlanmaydi.');
      }}
      var ok = await snapshotDom();
      if (!ok) {{
        throw new Error('O\\'yin ekranini olib bo\\'lmadi.');
      }}
      stream = mirrorCanvas.captureStream(MIRROR_FPS);
      mirrorActive = true;
      mirrorLoop();
    }} else if (canvas && canvas.captureStream) {{
      stream = canvas.captureStream(30);
    }} else if (navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia) {{
      stream = await navigator.mediaDevices.getDisplayMedia({{ video: true, audio: false }});
    }} else {{
      throw new Error('Bu qurilmada video yozish qo\\'llab-quvvatlanmaydi.');
    }}

    var mimeType = pickMimeType();
    recorder = mimeType ? new MediaRecorder(stream, {{ mimeType: mimeType }}) : new MediaRecorder(stream);
    chunks = [];

    recorder.ondataavailable = function (e) {{
      if (e.data && e.data.size > 0) chunks.push(e.data);
    }};

    recorder.onstop = onRecorderStop;

    recorder.start(1000);

    dotEl.style.display = 'block';
    setStatus('🔴 Yozilmoqda — o\\'ynang, tugatgach TO\\'XTATISHni bosing');
    btnStop.disabled = false;
  }} catch (err) {{
    mirrorActive = false;
    setStatus('❌ Xato: ' + (err && err.message ? err.message : err));
    btnRecord.disabled = false;
  }}
}}

function stopRecording() {{
  btnStop.disabled = true;
  mirrorActive = false;
  if (recorder && recorder.state !== 'inactive') {{
    recorder.stop();
  }}
  if (stream) {{
    stream.getTracks().forEach(function (t) {{ t.stop(); }});
  }}
  dotEl.style.display = 'none';
}}

async function onRecorderStop() {{
  setStatus('⏳ Video yuborilmoqda...');
  lastBlob = new Blob(chunks, {{ type: 'video/webm' }});
  await uploadBlob(lastBlob);
}}

async function uploadBlob(blob) {{
  try {{
    var res = await fetch('/api/recording/upload?token=' + encodeURIComponent(TOKEN), {{
      method: 'POST',
      headers: {{ 'Content-Type': 'video/webm' }},
      body: blob
    }});

    if (!res.ok) {{
      var body = await res.json().catch(function () {{ return {{}}; }});
      throw new Error(body.detail || ('HTTP ' + res.status));
    }}

    setStatus('✅ Yuborildi! Botga qayting.');
    setTimeout(function () {{
      if (tg) {{ try {{ tg.close(); }} catch (e) {{}} }}
    }}, 1200);
  }} catch (err) {{
    setStatus('❌ Yuborishda xato: ' + (err && err.message ? err.message : err) + ' — qayta urinib ko\\'ring');
    btnRecord.disabled = false;
    btnRecord.textContent = '🔁 QAYTA YUBORISH';
    btnRecord.onclick = function () {{ uploadBlob(lastBlob); }};
  }}
}}

btnRecord.addEventListener('click', startRecording);
btnStop.addEventListener('click', stopRecording);
</script>
</body>
</html>"""


@router.get("/record/{slug}")
async def serve_recorder(slug: str, token: str = "") -> HTMLResponse:
    if not _safe_slug(slug) or not token:
        return HTMLResponse(
            "<h3>Noto'g'ri so'rov</h3>",
            status_code=400,
        )

    html = _PAGE_TEMPLATE.format(slug=slug, token=token)

    return HTMLResponse(html)

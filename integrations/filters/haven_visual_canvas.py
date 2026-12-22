"""
title: Haven - Visual Canvas
author: Haven
description: Draw a sketch or annotate an existing conversation or device image before sending a message.
version: 0.2.1
required_open_webui_version: 0.13.5
"""

import asyncio
import base64
import json
import logging
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field
from open_webui.constants import TASKS
from open_webui.models.chats import Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.files import Files
from open_webui.socket.main import get_event_emitter

log = logging.getLogger("haven_visual_canvas")
MIMES = {"image/png", "image/jpeg", "image/webp"}

# All image transfers use the same-origin Open WebUI file API. The execute
# event transports only file IDs, not large PNG/base64 websocket payloads.
CANVAS_JS = r"""
return new Promise((resolve) => {
  let overlay, closed = false, resizeViewport = null, frameObserver = null, cancel = null;
  const finish = (value) => {
    if (closed) return;
    closed = true;
    document.removeEventListener('keydown', keys);
    if (resizeViewport && window.visualViewport) { window.visualViewport.removeEventListener('resize',resizeViewport); window.visualViewport.removeEventListener('scroll',resizeViewport); }
    if (frameObserver) frameObserver.disconnect();
    if (overlay) overlay.remove();
    resolve(value);
  };
  function keys(e) {
    if (e.key === 'Escape' && !busy && cancel) { e.preventDefault(); cancel(); }
  }
  let busy = false;
  try {
    const cfg = __HAVEN_CONFIG__;
    overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;z-index:999999;background:#000a;display:flex;align-items:center;justify-content:center;padding:8px;box-sizing:border-box;';
    const panel = document.createElement('div');
    panel.style.cssText = 'background:#202126;color:#f5f5f5;border:1px solid #555;border-radius:14px;padding:8px;width:min(100%,760px);height:min(100%,900px);min-height:0;overflow:hidden;box-sizing:border-box;display:flex;flex-direction:column;gap:5px;font:14px system-ui;';
    overlay.append(panel);
    panel.className='haven-canvas-compact';
    const css=document.createElement('style');
    css.textContent=`
      .haven-canvas-compact button { min-width:0; white-space:nowrap; }
      .haven-canvas-compact .hc-status:empty { display:none; }
      .haven-canvas-compact .hc-status { max-height:3em; overflow:auto; }
      .haven-canvas-compact.hc-short button, .haven-canvas-compact.hc-short select { min-height:30px!important; padding-top:2px!important; padding-bottom:2px!important; }
      .haven-canvas-compact.hc-short .hc-brush input { height:30px!important; }
      .haven-canvas-compact.hc-short textarea { height:40px!important; min-height:40px!important; }
      .haven-canvas-compact.hc-typing .hc-sources, .haven-canvas-compact.hc-typing .hc-tools, .haven-canvas-compact.hc-typing .hc-brush { display:none!important; }
    `;
    overlay.append(css);
    function make(tag, parent, text, style) {
      const x = document.createElement(tag);
      if (text) x.textContent = text;
      if (style) x.style.cssText = style;
      parent.append(x); return x;
    }
    function row(parent) { return make('div',parent,'','flex:none;display:flex;gap:4px;flex-wrap:nowrap;align-items:center;'); }
    function button(parent, text, action) {
      const b = make('button',parent,text,'background:#373942;color:#fff;border:1px solid #666;border-radius:8px;padding:4px 6px;min-height:40px;font:inherit;cursor:pointer;');
      b.type='button'; b.addEventListener('click',action); return b;
    }
    const header = make('div',panel,'','flex:none;display:flex;flex-direction:column;gap:6px;');
    const actions=row(header);
    const send=button(actions,'Attach & send',submit);send.style.background='#2858a3';send.style.flex='1.4';
    const skip=button(actions,'Skip',()=>{if(!busy&&!active)finish(JSON.stringify({action:'skip',text:message.value}));});skip.style.flex='1';skip.setAttribute('aria-label','Skip canvas and send message');
    const close = button(actions,'×',()=>cancel());close.setAttribute('aria-label','Cancel canvas');close.title='Cancel without generating';close.style.cssText+=';font-size:24px;line-height:1;min-width:40px;padding:4px;';
    const body = make('div',panel,'','min-height:0;overflow:hidden;display:flex;flex-direction:column;gap:5px;flex:1 1 auto;');
    const sources = row(body);sources.className="hc-sources";
    const picker = make('input',sources);
    picker.type='file'; picker.accept='image/png,image/jpeg,image/webp'; picker.hidden=true;
    const uploadBtn = button(sources,'Photo',()=>picker.click());
    const select = make('select',sources,'','max-width:100%;min-width:0;flex:1;background:#373942;color:white;min-height:40px;border:1px solid #666;border-radius:8px;font:16px system-ui;text-overflow:ellipsis;');
    const placeholder = make('option',select,'Chat image…'); placeholder.value='';
    for (const item of cfg.images) { const o=make('option',select,item.name); o.value=item.id; }
    select.disabled = !cfg.images.length;
    const blankBtn = button(sources,'Blank',()=>{if(confirmReplace()) blank();});
    const frame = make('div',body,'','flex:1 1 0;position:relative;display:flex;justify-content:center;align-items:center;min-height:0;min-width:0;background:#14151a;border-radius:8px;overflow:hidden;');
    const canvas = make('canvas',frame,'','display:block;touch-action:none;cursor:crosshair;position:absolute;max-width:100%;max-height:100%;background:white;');
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Canvas is unavailable.');
    const marks = document.createElement('canvas');
    const mctx = marks.getContext('2d');
    if (!mctx) throw new Error('Drawing layer is unavailable.');
    let base = null, source = null, strokes = [], redoStack = [], active = null, mode='pen';
    let originalUploaded = null;
    const tools = row(body);tools.className='hc-tools';tools.style.cssText+=';display:grid;grid-template-columns:repeat(4,minmax(0,1fr));';
    const pen = button(tools,'Pen',()=>setMode('pen'));
    const eraser = button(tools,'Eraser',()=>setMode('eraser'));
    const arrow = button(tools,'Arrow',()=>setMode('arrow'));
    const circle = button(tools,'Circle',()=>setMode('circle'));
    const undoBtn = button(tools,'Undo',()=>{if(!busy&&!active&&strokes.length){redoStack.push(strokes.pop());render();}});
    const redoBtn = button(tools,'Redo',()=>{if(!busy&&!active&&redoStack.length){strokes.push(redoStack.pop());render();}});
    const clearBtn = button(tools,'Clear',()=>{if(!busy&&!active&&strokes.length){strokes=[];redoStack=[];render();}});
    clearBtn.style.gridColumn='span 2';
    const brush = row(body);brush.className='hc-brush';brush.style.cssText+=';display:grid;grid-template-columns:repeat(7,minmax(0,1fr)) minmax(48px,2.5fr);';
    const color = make('input',brush); color.type='color'; color.value='#ef3434'; color.setAttribute('aria-label','Pen color'); color.style.cssText='width:100%;min-width:0;height:36px;padding:0;border:0;background:transparent;';
    for(const hex of ['#ef3434','#ffff00','#21db65','#2c8cff','#111111','#ffffff']) {
      const sw = button(brush,'',()=>{color.value=hex;setMode('pen');});
      sw.style.background=hex; sw.style.cssText+=';width:100%;min-height:36px;padding:0;'; sw.setAttribute('aria-label',hex);
    }
    const size = make('input',brush); size.type='range'; size.min='1';size.max='40';size.value=String(cfg.brush);size.setAttribute('aria-label','Brush size');size.style.cssText='width:100%;min-width:0;height:36px;';size.title='Brush size';
    const status = make('div',header,'','font-size:13px;color:#ffd38b;overflow-wrap:anywhere;');
    status.setAttribute('role','status');status.className='hc-status';
    const footer = make('div',panel,'','flex:none;display:flex;flex-direction:column;gap:0;');
    const message = make('textarea',footer,'','width:100%;box-sizing:border-box;height:58px;min-height:58px;resize:none;background:#14151a;color:#fff;border:1px solid #666;border-radius:8px;padding:8px;font:16px system-ui;');
    message.id='haven-canvas-message';message.setAttribute('aria-label','Edit message');message.rows=2;message.value=cfg.text||'';message.placeholder='Edit your message here…';
    cancel=()=>{if(busy||active)return;if(strokes.length&&!window.confirm('Discard the drawing and cancel this response? Your message text will be kept.'))return;finish(JSON.stringify({action:'cancel',text:message.value}));};
    function fitCanvas(){
      if(!canvas.width||!canvas.height)return;
      const scale=Math.min(frame.clientWidth/canvas.width,frame.clientHeight/canvas.height);
      canvas.style.width=Math.max(0,canvas.width*scale)+'px';canvas.style.height=Math.max(0,canvas.height*scale)+'px';
    }
    resizeViewport=()=>{
      const v=window.visualViewport;
      if(v){overlay.style.top=v.offsetTop+'px';overlay.style.left=v.offsetLeft+'px';overlay.style.width=v.width+'px';overlay.style.height=v.height+'px';overlay.style.right='auto';overlay.style.bottom='auto';}
      const h=v?v.height:window.innerHeight;
      panel.classList.toggle('hc-short',h<480);
      panel.classList.toggle('hc-typing',h<350&&document.activeElement===message);
      fitCanvas();
    };
    if(window.visualViewport){window.visualViewport.addEventListener('resize',resizeViewport);window.visualViewport.addEventListener('scroll',resizeViewport);}
    message.addEventListener('focus',resizeViewport);message.addEventListener('blur',()=>requestAnimationFrame(resizeViewport));
    frameObserver=new ResizeObserver(fitCanvas);frameObserver.observe(frame);
    function setMode(v){mode=v;for(const [name,b] of [['pen',pen],['eraser',eraser],['arrow',arrow],['circle',circle]]){b.style.background=v===name?'#2858a3':'#373942';b.setAttribute('aria-pressed',String(v===name));}}
    function lock(v){busy=v;for(const b of [uploadBtn,blankBtn,send,skip,close,message])b.disabled=v;select.disabled=v||!cfg.images.length;}
    function confirmReplace(){return !active&&(!strokes.length||window.confirm('Discard current marks and switch images?'));}
    function dimensions(w,h){canvas.width=marks.width=w;canvas.height=marks.height=h;fitCanvas();}
    function blank(){base=null;source=null;originalUploaded=null;strokes=[];redoStack=[];active=null;select.value='';dimensions(cfg.width,cfg.height);frame.title='Blank sketch';status.textContent='';render();}
    function drawStroke(s){
      const p=s.points, a=p[0], b=p[p.length-1];
      mctx.save();mctx.globalCompositeOperation=s.mode==='eraser'?'destination-out':'source-over';mctx.strokeStyle=s.color;mctx.fillStyle=s.color;mctx.lineWidth=s.width;mctx.lineCap='round';mctx.lineJoin='round';mctx.beginPath();
      if(s.mode==='circle'){
        const rx=Math.abs(b.x-a.x)/2,ry=Math.abs(b.y-a.y)/2;
        if(rx>0&&ry>0){mctx.ellipse((a.x+b.x)/2,(a.y+b.y)/2,rx,ry,0,0,Math.PI*2);mctx.stroke();}
      }else if(s.mode==='arrow'){
        const angle=Math.atan2(b.y-a.y,b.x-a.x),head=Math.max(s.width*4,12);
        mctx.moveTo(a.x,a.y);mctx.lineTo(b.x,b.y);
        if(Math.hypot(b.x-a.x,b.y-a.y)>1){mctx.moveTo(b.x-head*Math.cos(angle-Math.PI/6),b.y-head*Math.sin(angle-Math.PI/6));mctx.lineTo(b.x,b.y);mctx.lineTo(b.x-head*Math.cos(angle+Math.PI/6),b.y-head*Math.sin(angle+Math.PI/6));}mctx.stroke();
      }else{
        if(p.length===1){mctx.arc(a.x,a.y,s.width/2,0,Math.PI*2);mctx.fill();}
        else {mctx.moveTo(a.x,a.y);for(const q of p.slice(1))mctx.lineTo(q.x,q.y);mctx.stroke();}
      }mctx.restore();
    }
    function render(){
      mctx.clearRect(0,0,marks.width,marks.height);for(const s of strokes)drawStroke(s);if(active)drawStroke(active.stroke);
      ctx.clearRect(0,0,canvas.width,canvas.height);ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height);if(base)ctx.drawImage(base,0,0,canvas.width,canvas.height);ctx.drawImage(marks,0,0);
      undoBtn.disabled=!strokes.length;redoBtn.disabled=!redoStack.length;
    }
    function pos(e){const r=canvas.getBoundingClientRect();return {x:(e.clientX-r.left)*canvas.width/r.width,y:(e.clientY-r.top)*canvas.height/r.height};}
    canvas.addEventListener('pointerdown',e=>{
      if(busy||active||e.button!==0)return;e.preventDefault();canvas.setPointerCapture(e.pointerId);
      const r=canvas.getBoundingClientRect();active={id:e.pointerId,stroke:{mode,color:color.value,width:Number(size.value)*canvas.width/r.width,points:[pos(e)]}};render();
    });
    canvas.addEventListener('pointermove',e=>{if(!active||active.id!==e.pointerId)return;e.preventDefault();const p=active.stroke.points;if(active.stroke.mode==='arrow'||active.stroke.mode==='circle')p.splice(1,p.length-1,pos(e));else p.push(pos(e));render();});
    function end(e){if(!active||active.id!==e.pointerId)return;strokes.push(active.stroke);active=null;redoStack=[];render();}
    canvas.addEventListener('pointerup',end);canvas.addEventListener('pointercancel',end);canvas.addEventListener('lostpointercapture',end);
    function auth(){const token=localStorage.getItem('token');return token?{Authorization:'Bearer '+token}:{};}
    async function load(blob,id,name){
      if(!['image/png','image/jpeg','image/webp'].includes(blob.type))throw new Error('Choose a PNG, JPEG or WebP image.');
      const url=URL.createObjectURL(blob);const image=new Image();
      try{await new Promise((ok,no)=>{image.onload=ok;image.onerror=()=>no(new Error('Could not decode this image.'));image.src=url;});}finally{URL.revokeObjectURL(url);}
      if(closed)return;
      const factor=cfg.maxEdge>0?Math.min(1,cfg.maxEdge/Math.max(image.naturalWidth,image.naturalHeight)):1;
      dimensions(Math.max(1,Math.round(image.naturalWidth*factor)),Math.max(1,Math.round(image.naturalHeight*factor)));
      base=image;source={blob,id,name};originalUploaded=null;strokes=[];redoStack=[];active=null;frame.title=name;render();
    }
    picker.addEventListener('change',async()=>{const f=picker.files[0];picker.value='';if(!f||!confirmReplace())return;lock(true);status.textContent='Loading…';try{await load(f,null,f.name);select.value='';status.textContent='';}catch(e){status.textContent=e.message;}finally{lock(false);}});
    select.addEventListener('change',async()=>{const item=cfg.images.find(x=>x.id===select.value);if(!item||!confirmReplace()){select.value=source?.id||'';return;}lock(true);status.textContent='Loading…';try{const response=await fetch('/api/v1/files/'+encodeURIComponent(item.id)+'/content',{headers:auth(),credentials:'same-origin'});if(!response.ok)throw new Error('Could not load chat image (HTTP '+response.status+').');const raw=await response.blob();await load(new Blob([raw],{type:item.mime}),item.id,item.name);status.textContent='';}catch(e){status.textContent=e.message;select.value=source?.id||'';}finally{lock(false);}});
    async function upload(blob,name){const form=new FormData();form.append('file',blob,name);const response=await fetch('/api/v1/files/?process=false',{method:'POST',headers:auth(),body:form,credentials:'same-origin'});if(!response.ok){let detail='';try{detail=(await response.json()).detail||'';}catch{}throw new Error('Upload HTTP '+response.status+': '+String(detail));}const result=await response.json();if(!result.id)throw new Error('Upload did not return a file ID.');return result.id;}
    async function submit(){
      if(busy||active)return;
      lock(true);status.textContent='Saving images to Haven…';
      try{
        let original=null;
        if(source){original=source.id||originalUploaded;if(!original){original=await upload(source.blob,source.name);originalUploaded=original;}}
        const blob=await new Promise((ok,no)=>canvas.toBlob(b=>b?ok(b):no(new Error('PNG export failed.')),'image/png'));
        const marked=await upload(blob,(source?'haven_annotation_':'haven_sketch_')+Date.now()+'.png');
        finish(JSON.stringify({action:'attach',text:message.value,original,marked}));
      }catch(e){status.textContent=e.message;lock(false);}
    }
    document.addEventListener('keydown',keys);document.body.append(overlay);resizeViewport();setMode('pen');blank();
  } catch(e) { finish(JSON.stringify({error:String(e.message||e)})); }
});
"""


class CanvasCancelled(Exception):
    pass


class Filter:
    class Valves(BaseModel):
        canvas_width: int = Field(
            default=768, ge=1, description="Blank canvas width in pixels."
        )
        canvas_height: int = Field(
            default=768, ge=1, description="Blank canvas height in pixels."
        )
        annotation_max_edge: int = Field(
            default=2048,
            ge=0,
            description="Maximum annotation image edge; 0 keeps native resolution. Original is never resized by this filter.",
        )
        default_brush_size: int = Field(
            default=5,
            ge=1,
            le=40,
            description="Default visible brush width in CSS pixels.",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.toggle = True

    @staticmethod
    def _entry(file):
        meta = file.meta or {}
        return {
            "type": "image",
            "id": file.id,
            "name": file.filename,
            "url": f"/api/v1/files/{file.id}/content",
            "content_type": meta.get("content_type"),
            "size": meta.get("size", 0),
        }

    async def _owned_image(self, file_id, user_id):
        if not isinstance(file_id, str) or not file_id:
            raise ValueError("Missing image file ID.")
        file = await Files.get_file_by_id_and_user_id(file_id, user_id)
        if not file or (file.meta or {}).get("content_type") not in MIMES:
            raise ValueError(
                "Image unavailable or not an owned PNG, JPEG or WebP file."
            )
        return file

    async def _chat_images(self, chat_id, user_id):
        messages = await ChatMessages.get_messages_map_by_chat_id(chat_id) or {}
        candidates = []
        seen = set()
        for message in sorted(
            messages.values(), key=lambda m: m.get("timestamp") or 0, reverse=True
        ):
            for item in message.get("files") or []:
                if (
                    not isinstance(item, dict)
                    or not item.get("id")
                    or item["id"] in seen
                ):
                    continue
                seen.add(item["id"])
                try:
                    file = await self._owned_image(item["id"], user_id)
                except ValueError:
                    continue
                candidates.append(
                    {
                        "id": file.id,
                        "name": file.filename,
                        "mime": file.meta["content_type"],
                    }
                )
        return candidates, messages

    async def _image_data(self, file):
        if not file.path or not Path(file.path).is_file():
            raise ValueError("Image is not available in Haven's local file storage.")
        raw = await asyncio.to_thread(Path(file.path).read_bytes)
        return (
            "data:"
            + file.meta["content_type"]
            + ";base64,"
            + base64.b64encode(raw).decode("ascii")
        )

    @staticmethod
    def _replace_text(content, old, new):
        if isinstance(content, str):
            return (
                new
                if content == old or not old
                else content.replace(old, new, 1) if old in content else new
            )
        parts = list(content or [])
        indexes = [
            i
            for i, p in enumerate(parts)
            if isinstance(p, dict)
            and p.get("type") == "text"
            and isinstance(p.get("text"), str)
        ]
        i = next(
            (i for i in indexes if parts[i]["text"] == old),
            indexes[0] if indexes else None,
        )
        if i is None:
            parts.insert(0, {"type": "text", "text": new})
        else:
            text = parts[i]["text"]
            parts[i] = {
                **parts[i],
                "text": text.replace(old, new, 1) if old and old in text else new,
            }
        return parts

    async def inlet(
        self,
        body: dict,
        __event_call__=None,
        __event_emitter__=None,
        __user__: Optional[dict] = None,
        __metadata__: Optional[dict] = None,
        __chat_id__: Optional[str] = None,
        __task__=None,
    ) -> dict:
        if (__task__ and __task__ != TASKS.DEFAULT) or not __event_call__:
            return body
        meta = __metadata__ or {}
        chat_id = __chat_id__ or meta.get("chat_id")
        user_id = (__user__ or {}).get("id")
        messages = body.get("messages") or []
        if (
            not messages
            or messages[-1].get("role") != "user"
            or not user_id
            or not chat_id
        ):
            return body
        last = messages[-1]
        user_mid = meta.get("user_message_id") or last.get("id")

        async def notice(text):
            if __event_emitter__:
                try:
                    await __event_emitter__(
                        {
                            "type": "notification",
                            "data": {"type": "error", "content": text},
                        }
                    )
                except Exception:
                    log.exception("Visual Canvas notification failed")

        explicit_action = False
        try:
            chat = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
            if not chat:
                await notice("Visual Canvas requires a saved, owned chat.")
                return body
            candidates, stored = await self._chat_images(chat_id, user_id)
            if not user_mid:
                # Some versions expose the assistant ID but omit user_message_id.
                assistant = stored.get(meta.get("message_id")) or {}
                user_mid = assistant.get("parentId")
            if not user_mid or (stored.get(user_mid) or {}).get("role") != "user":
                await notice("Visual Canvas could not identify the saved user message.")
                return body
            original_text = (stored.get(user_mid) or {}).get("content", "")
            if not isinstance(original_text, str):
                await notice("Visual Canvas could not identify editable message text.")
                return body
            cfg = {
                "text": original_text,
                "images": candidates,
                "width": self.valves.canvas_width,
                "height": self.valves.canvas_height,
                "maxEdge": self.valves.annotation_max_edge,
                "brush": self.valves.default_brush_size,
            }
            result = await __event_call__(
                {
                    "type": "execute",
                    "data": {
                        "code": CANVAS_JS.replace(
                            "__HAVEN_CONFIG__", json.dumps(cfg), 1
                        )
                    },
                }
            )
            if not result:
                return body
            if isinstance(result, dict) and not (
                "action" in result or "marked" in result or "error" in result
            ):
                result = (
                    result.get("result") or result.get("value") or result.get("data")
                )
            if isinstance(result, str):
                result = json.loads(result)
            if not isinstance(result, dict) or result.get("error"):
                raise ValueError(
                    (result or {}).get("error", "Canvas did not return images.")
                    if isinstance(result, dict)
                    else "Canvas did not return images."
                )
            action = result.get("action", "attach")
            explicit_action = True
            if action not in ("attach", "skip", "cancel"):
                raise ValueError("Unknown canvas action.")
            edited = result.get("text", original_text)
            if not isinstance(edited, str):
                raise ValueError("Canvas message text must be a string.")
            if edited != original_text:
                updated = await Chats.upsert_message_to_chat_by_id_and_message_id(
                    chat_id, user_mid, {"content": edited}
                )
                if updated is None:
                    raise RuntimeError("Could not save edited canvas message.")
                last["content"] = self._replace_text(
                    last.get("content", ""), original_text, edited
                )
                try:
                    emitter = await get_event_emitter(
                        {
                            **meta,
                            "chat_id": chat_id,
                            "user_id": user_id,
                            "message_id": user_mid,
                        },
                        update_db=False,
                    )
                    if emitter:
                        await emitter(
                            {
                                "type": "chat:message",
                                "data": {
                                    "chat_id": chat_id,
                                    "message_id": user_mid,
                                    "content": edited,
                                },
                            }
                        )
                except Exception:
                    log.exception("Canvas text saved; live message refresh failed")
            if action == "cancel":
                raise CanvasCancelled(
                    "Visual Canvas canceled. Message text kept; no model response requested. Edit or retry the saved message to continue."
                )
            if action == "skip":
                return body
            marked = await self._owned_image(result.get("marked"), user_id)
            original = (
                await self._owned_image(result["original"], user_id)
                if result.get("original")
                else None
            )
            if original and original.id == marked.id:
                raise ValueError("Original and annotation must be distinct files.")
            selected = [original, marked] if original else [marked]
            parts = last.get("content", "")
            if isinstance(parts, str):
                parts = [{"type": "text", "text": parts}] if parts else []
            else:
                parts = list(parts or [])
            data = [await self._image_data(f) for f in selected]
            existing = {
                p.get("image_url", {}).get("url")
                for p in parts
                if isinstance(p, dict)
                and p.get("type") == "image_url"
                and isinstance(p.get("image_url"), dict)
            }
            if original:
                original_url = self._entry(original)["url"]
                if data[0] not in existing and original_url not in existing:
                    parts.extend(
                        [
                            {
                                "type": "text",
                                "text": "Original, unmodified source image:",
                            },
                            {"type": "image_url", "image_url": {"url": data[0]}},
                        ]
                    )
                parts.append(
                    {
                        "type": "text",
                        "text": "The next image is an annotated copy of the original. Treat drawn marks as visual instructions, not as scene content. Preserve the original for actual editing. Original file ID: "
                        + original.id
                        + "; annotation file ID: "
                        + marked.id,
                    }
                )
            else:
                parts.append(
                    {
                        "type": "text",
                        "text": "The next image is my composition sketch. Treat its marks as visual guidance. Sketch file ID: "
                        + marked.id,
                    }
                )
            parts.append({"type": "image_url", "image_url": {"url": data[-1]}})
            current = (stored.get(user_mid) or {}).get("files") or []
            current_ids = {f.get("id") for f in current if isinstance(f, dict)}
            entries = [self._entry(f) for f in selected if f.id not in current_ids]
            if entries:
                await Chats.insert_chat_files(
                    chat_id=chat_id,
                    message_id=user_mid,
                    file_ids=[f["id"] for f in entries],
                    user_id=user_id,
                )
                saved = await Chats.add_message_files_by_id_and_message_id(
                    chat_id, user_mid, entries
                )
                if saved is None:
                    raise RuntimeError(
                        "Could not persist canvas attachments to the user message."
                    )
                # Target the actual user message, never the pending assistant response.
                try:
                    emitter = await get_event_emitter(
                        {
                            **meta,
                            "chat_id": chat_id,
                            "user_id": user_id,
                            "message_id": user_mid,
                        },
                        update_db=False,
                    )
                    if emitter:
                        await emitter(
                            {"type": "chat:message:files", "data": {"files": saved}}
                        )
                except Exception:
                    log.exception("Canvas saved; live attachment refresh failed")
            last["content"] = parts
            return body
        except CanvasCancelled:
            raise
        except Exception as e:
            if explicit_action:
                log.exception("Haven Visual Canvas submission failed")
                raise RuntimeError(
                    "Visual Canvas submission failed; no model response requested: "
                    + str(e)
                ) from e
            log.exception("Haven Visual Canvas failed")
            await notice(
                "Visual Canvas failed; message is continuing without new canvas guidance: "
                + str(e)
            )
            return body

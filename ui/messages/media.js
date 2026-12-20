'use strict';
const uploads=new Map(), previews=new Map(), loadingImages=new Map();
const bytesText=n=>+n>=1048576?(+n/1048576).toFixed(2)+' MiB':+n>=1024?(+n/1024).toFixed(1)+' KiB':num(n)+' B';
const uploadTypes=['image/png','image/jpeg','image/webp','image/gif'];
const leftCount=q=>Math.max(0,+q.limitCount-Number(q.usedCount));
const leftBytes=q=>Math.max(0,+q.limitBytes-Number(q.usedBytes));
function validateFile(file,kind,q) {
    requireThat(file?.size>0,'请选择非空文件。');
    requireThat(leftCount(q)>0 && file.size<=leftBytes(q),'今日剩余次数或容量不足。');
    if(kind==='file') {
        const ext=file.name.split('.').pop().toLowerCase();
        requireThat(q.filesEnabled && file.name.includes('.') && q.extensions?.includes(ext),'站点不支持此类型的文件。');
        requireThat(file.name.length<=160 && new TextEncoder().encode(file.name).length<=240,'文件名过长。');
        requireThat(file.size<=+q.maxFileBytes,'文件超过单次限制。');
    } else {
        requireThat(uploadTypes.includes(file.type),'图片仅支持 JPEG、PNG、WebP 或 GIF。');
        requireThat(file.size<=+q.maxImageBytes,'图片超过单张限制。');
    }
}
function quotaView(q) {
    return div('quotaBlock',div('bar',span('strong','今日剩余'),span('green',leftCount(q)+' 次 · '+bytesText(leftBytes(q)))),
        div('muted','图片、文件和本地表情共用额度，每日北京时间零点重置。'),
        div('muted','单图 ≤ '+bytesText(q.maxImageBytes)+' · JPEG / PNG / WebP / GIF'),
        div('muted',q.filesEnabled?'单文件 ≤ '+bytesText(q.maxFileBytes)+' · '+q.extensions.join(' / ').toUpperCase()+
            ' · 默认保留 '+q.fileRetentionDays+' 天':'当前站点未开放文件上传。'));
}
function mediaTools(c) {
    const pending=uploads.get(c.id);
    return [btn('图片',()=>selectFile(c,'image'),'link'),btn('文件',()=>selectFile(c,'file'),'link'),
        btn('收藏',()=>stickerPanel(c),'link','收藏表情'),
        btn('额度',async()=>{const q=await api('quota');if(same(c))modal('媒体上传额度',quotaView(q));},'link'),
        pending?btn('待发附件',()=>uploadDialog(c,pending),'link gold pendingMedia'):null];
}
function selectFile(c,kind) {
    if(uploads.has(c.id))return uploadDialog(c,uploads.get(c.id));
    const picker=el('input');
    picker.type='file';
    if(kind!=='file')picker.accept=uploadTypes.join(',');
    picker.onchange=()=>{if(picker.files[0])stageFile(c,picker.files[0],kind).catch(fail);};
    picker.click();
}
function attachFiles(c,node,editor) {
    const insert=files=>{
        if(files.length!==1){notify('请一次选择一个附件。');return;}
        const file=files[0];
        stageFile(c,file,uploadTypes.includes(file.type)?'image':'file').catch(fail);
    };
    editor.onpaste=e=>{
        if(e.clipboardData.files.length) {e.preventDefault();insert(e.clipboardData.files);}
    };
    node.ondragover=e=>{if(e.dataTransfer.types.includes('Files')){e.preventDefault();node.classList.add('dragging');}};
    node.ondragleave=()=>node.classList.remove('dragging');
    node.ondrop=e=>{e.preventDefault();node.classList.remove('dragging');insert(e.dataTransfer.files);};
}
function asData(file) {
    return new Promise((resolve,reject)=>{
        const reader=new FileReader();
        reader.onload=()=>resolve(reader.result);
        reader.onerror=()=>reject(new Error('读取失败，请重新选择文件。'));
        reader.readAsDataURL(file);
    });
}
async function stageFile(c,file,kind,caption=null) {
    if(!same(c))return;
    if(uploads.has(c.id))return uploadDialog(c,uploads.get(c.id));
    const box=modal('准备附件',div('muted','正在核对上传额度和文件限制…'));
    box.independentOfHistory=caption!==null;
    let q;
    try {
        q=await api('quota');
        validateFile(file,kind,q);
        const data=await asData(file);
        if(!box.isConnected || !same(c))return;
        const task={c:c.id,kind,q,data,name:file.name,size:file.size,operationId:nonce(),note:caption,
            replyToMessageId:caption!==null?null:quote?.id||null,joinedSequence:c.joinedSequence};
        uploads.set(c.id,task);
        uploadDialog(c,task);
    } catch(e) {
        if(box.isConnected)box.replaceChildren(div('pre',e.message),...(q?[quotaView(q)]:[]));
    }
}
function showUploadProgress({operationId,value}) {
    for(const t of uploads.values())if(t.operationId===operationId && t.progress){
        t.progress.value=value;
        t.status.textContent=value===100?'正在核对上传回执…':'正在上传 '+value+'%';
    }
}
async function saveSticker(media,body) {
    try {await api('sticker',{media,body});}
    catch(err) {
        if(err.retryAfter)throw err;
        const latest=await api('stickers');
        if(latest.some(r=>r.mediaId===media)!==body.enabled)throw err;
    }
}
async function transmitAttachment(c,t) {
    if(!t.mediaId) {
        const replay=!!t.attempted;
        t.attempted=true;
        const result=await api('upload',{kind:t.kind,operationId:t.operationId,name:t.name,
            bytes:t.data.slice(t.data.indexOf(',')+1),replay});
        t.mediaId=result.mediaId;
    }
    requireThat(same(c) && session.active && canSpeak(c),'附件已上传，请回到原会话确认发送。');
    if(t.kind==='sticker') {
        await saveSticker(t.mediaId,{enabled:true,uploadOperationId:t.operationId});
        return;
    }
    const data={mediaId:t.mediaId};
    if(t.kind==='file')data.uploadOperationId=t.operationId;
    else if(t.note)data.caption=t.note;
    await deliver('card',c.id,{kind:t.kind,data,replyToMessageId:t.replyToMessageId,
        note:t.kind==='file'?t.note:null},c);
}
function uploadDialog(c,t) {
    if(t.busy){notify('正在传输附件，请等待回执。');return;}
    if(t.membershipChanged && String(c.joinedSequence)!==String(t.joinedSequence)) {
        ask('重新确认入群信息','已上传的附件尚未发送。确认将其发送到当前的「'+c.name+'」？','继续预览',()=>{
            t.membershipChanged=false;
            t.joinedSequence=c.joinedSequence;
            t.replyToMessageId=null;
            uploadDialog(c,t);
        });
        return;
    }
    const sticker=t.kind==='sticker', picture=t.kind!=='file';
    const caption=input(picture?'可选，随图片显示':'可选，另发一条留言',2000,t.note||'');
    caption.disabled=!!t.attempted;
    const preview=el('img','mediaPreview');
    if(picture)preview.src=t.data;
    t.progress=el('progress','mediaProgress');t.progress.max=100;t.progress.value=t.mediaId?100:0;
    t.status=div('muted',t.busy?'处理中…':t.mediaId?'已上传，继续原请求不会重复上传。':
        t.attempted?'上次上传待核对，将使用相同编号与文件。':'确认后占用一次上传额度。');
    const forget=btn(t.attempted?'放弃待核对请求':'移除附件',()=>{
        if(t.busy)return;
        const discard=()=>{uploads.delete(c.id);dismiss();if(same(c))$('body')?.querySelector('.pendingMedia')?.remove();};
        if(t.attempted)ask('放弃原请求','已上传的额度不会退回。结果未知时请先查看聊天记录，以免重复发送。','放弃',discard,true);
        else discard();
    },'link warn');
    const body=modal(sticker?'添加本地表情':'发送给「'+c.name+'」',[
        picture?preview:null,div('bar',span('trunc strong',t.name),span('muted',bytesText(t.size))),
        sticker?null:field(picture?'图片配文':'附言',caption),quotaView(t.q),t.progress,div('bar',t.status,forget)
    ],t.attempted?'重试原请求':sticker?'确认收藏':'上传并发送',async()=>{
        requireThat(!t.busy && same(c) && canSpeak(c) && session.active,'请回到原会话，等待当前操作完成。');
        requireThat(sticker || String(c.joinedSequence)===String(t.joinedSequence),'入群信息已变化，请核对原消息后重新选择。');
        if(!t.attempted)t.note=caption.value.trim()||null;
        t.busy=true;
        caption.disabled=forget.disabled=true;
        try {
            await transmitAttachment(c,t);
            uploads.delete(c.id);
            if(body.isConnected)dismiss();
            if(same(c))$('body')?.querySelector('.pendingMedia')?.remove();
            if(sticker)notify('已加入收藏表情。');
            else afterSend(c);
        } catch(e) {
            if(e.code==='membership-changed')t.membershipChanged=true;
            t.status.textContent=(t.mediaId?'上传成功，后续操作未确认。':'上传未确认。')+e.message;
            forget.textContent='放弃待核对请求';
            const submit=body.parentElement?.querySelector('.buttons .primary');
            if(submit)submit.textContent='重试原请求';
            if(!body.isConnected)notify(t.status.textContent);
            const tools=$('body')?.querySelector('.tools');
            if(same(c) && tools && !tools.querySelector('.pendingMedia'))
                tools.append(btn('待发附件',()=>uploadDialog(c,t),'link gold pendingMedia'));
            throw e;
        } finally {t.busy=false;forget.disabled=false;}
    });
    body.independentOfHistory=!t.replyToMessageId;
    $('dialog').cleanup=()=>{if(!t.attempted)uploads.delete(c.id);};
}
function mediaRef(m,d,kind='image') {
    return {kind,media:d.mediaId,m:m?.id,expiresAt:d.expiresAt,name:d.fileName,size:d.bytes};
}
async function saveMedia(ref) {
    const done=await api('saveMedia',{...ref,variant:'full'});
    if(done)notify('附件已保存。');
}
function expired(ref) {return ref.expiresAt && Date.parse(ref.expiresAt)<=Date.now();}
async function fetchImage(ref,variant) {
    requireThat(!expired(ref),'图片已过期。');
    const key=JSON.stringify([ref.m,ref.media,variant]);
    const prior=previews.get(key);
    if(prior && Date.parse(prior.expiresAt)>Date.now())return prior;
    if(loadingImages.has(key))return loadingImages.get(key);
    const load=api('image',{...ref,variant}).then(r=>{
        if(variant==='thumb') {
            if(previews.size>=40)previews.delete(previews.keys().next().value);
            previews.set(key,r);
        }
        return r;
    }).finally(()=>loadingImages.delete(key));
    loadingImages.set(key,load);
    return load;
}
function photo(ref,variant='thumb') {
    const host=div('mediaPhoto '+variant,'加载中…');
    let timer;
    async function load() {
        if(!host.isConnected)return;
        clearTimeout(timer);
        try {
            const r=await fetchImage(ref,variant);
            if(!host.isConnected)return;
            const img=el('img');img.alt='聊天图片';img.src=r.src;
            host.replaceChildren(img);
            const end=Math.min(Date.parse(r.expiresAt),ref.expiresAt?Date.parse(ref.expiresAt):Infinity);
            timer=setTimeout(()=>{host.replaceChildren('授权到期，点击重载');},Math.max(0,end-Date.now()));
        } catch(e) {
            host.replaceChildren(span('muted',expired(ref)?'已过期':e.message+' 点击重试'));
        }
    }
    host.onclick=e=>{if(!host.querySelector('img')){e.stopPropagation();load();}};
    const observer=new IntersectionObserver(entries=>{
        if(entries.some(x=>x.isIntersecting)){observer.disconnect();load();}
    });
    observer.observe(host);
    return host;
}
function fullImage(ref) {
    modal('查看大图',[photo(ref,'full'),div('inline',
        btn('另存为',()=>saveMedia(ref),'subtle'),
        ref.m?btn('收藏为表情',()=>favorite(ref),'subtle'):null)]);
}
async function favorite(ref) {
    await saveSticker(ref.media,{enabled:true,messageId:ref.m});
    notify('已加入收藏表情。');
}
function mediaCard(c,m) {
    const {data:d,kind,version}=m.card;
    const fallback=()=>div('record pre',m.body||'暂不支持此附件');
    if(!d || (+version!==1 && !(kind==='image' && +version===2)))return fallback();
    if(kind==='file') {
        const ref=mediaRef(m,d,kind);
        if(!ref.media || !ref.name)return fallback();
        const file=btn([span('fileType',ref.name.split('.').pop().slice(0,6).toUpperCase()),
            div('grow',span('trunc strong',ref.name),div('muted',bytesText(ref.size),
            expired(ref)?' · 已过期':' · 下载 ↓'),div('muted',ref.expiresAt?stamp(ref.expiresAt,true)+' 到期':''))],
            ()=>saveMedia(ref),'fileCard');
        file.disabled=!!expired(ref);return file;
    }
    const parts=+version===2?d.parts:[d];
    if(!Array.isArray(parts)||!parts.length)return fallback();
    const box=div('mediaCard '+kind);
    for(const part of parts){
        if(typeof part?.text==='string')box.append(div('pre',emojiParts(part.text,'inline')));
        else if(part?.mediaId) {
            const ref=mediaRef(m,part);
            const tile=btn(photo(ref),()=>fullImage(ref),'mediaTile');
            tile.style.aspectRatio=String(Math.max(.65,Math.min(2.4,+part.width/+part.height||1)));
            box.append(tile);
        }
    }
    if(d.caption)box.append(div('pre',emojiParts(d.caption,'inline')));
    return box.childElementCount?box:fallback();
}
function mediaActions(c,m,actions) {
    const {kind,data,version}=m.card||{};
    if(!['image','sticker','file'].includes(kind)||!data || +version!==1 || !data.mediaId)return;
    const ref=mediaRef(m,data,kind);
    if(expired(ref))return;
    actions.push(btn('另存为',()=>saveMedia(ref)));
    if(kind!=='file')actions.push(btn('收藏为表情',()=>favorite(ref)));
}
async function stickerPanel(c) {
    const grid=div('stickerGrid');
    const body=modal('表情',[emojiTabs(c,'收藏表情'),btn('添加本地图片',()=>selectFile(c,'sticker'),'subtle'),grid]);
    const rows=await api('stickers');
    if(!body.isConnected)return;
    if(!rows.length)grid.replaceChildren(span('muted','暂无收藏'));
    for(const row of rows) {
        const ref=mediaRef(null,row);
        const send=btn(photo(ref),async()=>{
            await sendCard(c,'sticker',{mediaId:row.mediaId},'');
            if(body.isConnected)dismiss();
        },'stickerTile','发送表情');
        grid.append(div('stack',send,btn('取消收藏',()=>ask('取消收藏','从我的收藏表情中移除？','确认移除',async()=>{
            await saveSticker(row.mediaId,{enabled:false});
            previews.clear();
            await stickerPanel(c);
        },true),'link')));
    }
}

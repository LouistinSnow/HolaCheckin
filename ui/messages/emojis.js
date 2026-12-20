'use strict';

// 网页以消息正文中的完整标记传递小橘芽。资源名只能来自本地目录表。
const superEmojis=new Map([
    ['[小橘芽·暗中观察]','peek'], ['[小橘芽·笑出眼泪]','laugh'], ['[小橘芽·贴贴]','hug'],
    ['[小橘芽·好耶]','hooray'], ['[小橘芽·委屈巴巴]','plead'], ['[小橘芽·累扁了]','flat'],
    ['[小橘芽·收到]','salute'], ['[小橘芽·气鼓鼓]','steam'], ['[小橘芽·吃瓜]','melon'],
    ['[小橘芽·晚安]','sleep'], ['[小橘芽·拿捏了]','shades'], ['[小橘芽·疯狂敲字]','typing']
]);
const commonEmojis=[
    '🌱 🍎 😊 👍 😂 🎉 👋 🤔 🥳 👀 ☕ ❤️',
    '😀 😄 😆 😅 🤣 😇 😉 😌 😍 🥰 😘 😋',
    '😛 🤗 😎 🤓 🥹 😮 😲 🙄 🥺 😭 😵 😴',
    '😈 🤫 🫣 🤝 🙌 👌 ✌ 🤞 🤟 👏 💪 🙏',
    '💚 🎈 🎁 🎂 🌻 🌈 🍓 🍉 🐟 🐱 🐶 🐻',
    '🤩 🎣 🌙' // 保留原桌面版的三个常用项。
].join(' ').split(' ');
const emojiMotion='(prefers-reduced-motion: no-preference)';

function superEmoji(token,mode) {
    const id=superEmojis.get(token);
    if(!id)return token;
    const picture=el('picture','superEmoji '+mode), img=el('img');
    const still='emoji/'+id+'-still.webp';
    picture.title=token;
    img.alt=token;
    img.draggable=false;
    img.loading='lazy';
    // 摘要只用缩略图。正文和面板预览遵循系统的减少动态效果设置。
    if(mode==='single'||mode==='inline'||mode==='choice') {
        const source=el('source');
        source.media=mode==='choice'?'not all':emojiMotion;
        source.srcset='emoji/'+id+'.webp';
        picture.append(source);
    }
    img.onerror=()=>{
        const source=picture.querySelector('source');
        if(source) {
            source.remove();
            img.src=still;
        } else picture.replaceWith(token);
    };
    picture.append(img);
    img.src=still;
    return picture;
}
function emojiParts(value,mode='compact') {
    const text=txt(value);
    if(!text.includes('[小橘芽·'))return [text];
    return text.split(/(\[小橘芽·[^\[\]\r\n]{1,12}\])/g).filter(Boolean)
        .map(piece=>superEmoji(piece,mode));
}

function emojiTabs(c,active) {
    const tabs=div('noticeTabs');
    for(const label of ['常用表情','收藏表情','超级表情']) {
        const button=btn(label,()=>{
            if(label===active)return;
            if(label==='收藏表情')return stickerPanel(c);
            emojiPanel(c,label);
        });
        button.setAttribute('aria-pressed',String(label===active));
        tabs.append(button);
    }
    return tabs;
}
function emojiPanel(c,category='超级表情') {
    const editor=draftInput;
    function choose(value) {
        requireThat(same(c)&&editor===draftInput&&editor.isConnected&&canSpeak(c),'请重新打开会话。');
        insertText(value);
        dismiss();
        editor.focus();
    }
    const special=category==='超级表情';
    const grid=div(special?'superGrid':'commonGrid');
    if(special) {
        for(const token of superEmojis.keys()) {
            const name=token.slice(token.indexOf('·')+1,-1);
            const art=superEmoji(token,'choice');
            const tile=btn([art,span('',name)],()=>choose(token),'superChoice',name);
            const source=art.querySelector('source');
            const toggle=()=>source.media=tile.matches(':hover,:focus-visible')?emojiMotion:'not all';
            tile.onmouseenter=tile.onmouseleave=tile.onfocus=tile.onblur=toggle;
            grid.append(tile);
        }
    } else {
        for(const e of commonEmojis)grid.append(btn(e,()=>choose(e),'emoji','添加表情 '+e));
    }
    modal('表情',[emojiTabs(c,category),grid,
        div('muted emojiHint',special?'小橘芽 · 选中后插入输入框，可和文字一起发送。':'选中后插入输入框。')]);
}

function draftPreview(editor) {
    const preview=div('emojiDraft trunc');
    function update() {
        const parts=emojiParts(editor.value,'draft');
        preview.hidden=!parts.some(p=>typeof p!=='string');
        preview.replaceChildren(...(preview.hidden?[]:parts));
    }
    editor.oninput=update;
    update();
    return preview;
}

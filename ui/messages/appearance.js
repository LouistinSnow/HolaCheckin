'use strict';
// 网页的基础头像使用系统表情，商城头像和装饰图层与本地文件按款式编号对应。
const basicFaces = {
    default:'🌱', sprout:'🌱', sun:'☀️', apple:'🍎', cat:'🐱', dog:'🐶', fox:'🦊', panda:'🐼',
    whale:'🐳', star:'🌟', moon:'🌙', coffee:'☕', rocket:'🚀', cherry:'🍒', strawberry:'🍓',
    orange:'🍊', peach:'🍑', rabbit:'🐰', bunny:'🐰', bear:'🐻', penguin:'🐧', owl:'🦉',
    leaf:'🍃', sunflower:'🌻', tulip:'🌷', clover:'🍀', mushroom:'🍄', turtle:'🐢',
    koala:'🐨', tiger:'🐯', lion:'🦁', unicorn:'🦄'
};

let drawingId=0;
function drawing(markup) {
    // 只接收随包附带的固定图层。克隆图案时让渐变、蒙版与裁剪路径互不干扰。
    const template=el('template');
    template.innerHTML=markup.replaceAll('skin-uid-', 'drawing-'+(++drawingId)+'-');
    return template.content;
}
function avatar(person,size=44,group=false) {
    const box=span('avatar');
    box.style.width=box.style.height=size+'px';
    const key=txt(person?.avatarKey);
    if(group) {
        box.classList.add('groupIcon');
        box.append(icon('people',size*.57));
        box.style.background=['#14785e','#5a80b6','#9765b1','#b97344'][hash(person?.id||person?.name)%4];
        return box;
    }
    function fallback() {
        box.classList.add('basicFace');
        box.style.fontSize=Math.round(size*.59)+'px';
        box.textContent=Object.hasOwn(basicFaces,key) ? basicFaces[key] : '🌱';
    }
    if(!Object.hasOwn(SHOP_ART.avatar,key)) fallback();
    else {
        const {effect,finish,color,svg}=SHOP_ART.avatar[key];
        const img=el('img','profile-portrait');
        img.alt=''; img.draggable=false;
        img.onerror=fallback;
        img.src='skins/'+key+'.webp';
        const frame=span('portrait-frame',img,drawing(svg));
        frame.dataset.effect=effect; frame.dataset.finish=finish;
        frame.style.color=color;
        box.append(frame);
    }
    return box;
}
function decorateBubble(box,key,outgoing,compact=false) {
    if(typeof key!=='string'||!Object.hasOwn(SHOP_ART.bubble,key)) return;
    const content=div('skin-content',...box.childNodes);
    box.classList.add('chat-bubble');
    box.dataset.bubbleSkin=key;
    box.dataset.side=outgoing?'outgoing':'incoming';
    if(compact)box.dataset.compact='true';
    box.replaceChildren(drawing(SHOP_ART.bubble[key]),content);
}
function walletCard(key,name='') {
    if(!Object.hasOwn(SHOP_ART.card,key)) key='default';
    const spec=SHOP_ART.card[key];
    const surface=span('cosmetic-card-sample wallet-card-surface');
    surface.dataset.cardSkin=key;
    if(key==='default')surface.append(drawing(spec.svg));
    else {
        const plate=span('card-printed-ground');
        surface.append(plate);
        if(spec.engraved)surface.append(span('card-engraved-die',drawing(spec.svg)));
        else plate.append(drawing(spec.svg));
    }
    surface.append(span('fruit-card-finish',span('fruit-card-light',span('card-lustre-wash')),span('fruit-foil-sweep')));
    if(name)surface.append(span('fruit-card-brand',el('b','','Hola'),span('fruit-card-product','果果钱包')),
        span('sample-title trunc',name));
    return surface;
}
function sampleBubble(skin,body,mine,compact) {
    const box=div('bubble',span('pre',body));
    decorateBubble(box,skin.key,mine,compact);
    return box;
}
function skinSample(pool,skin,large=false) {
    if(pool==='avatar')return avatar({avatarKey:skin.key},large?148:84);
    if(pool==='card')return walletCard(skin.key,skin.name);
    if(!large)return sampleBubble(skin,'今天见！',true,true);
    return div('sampleChat',sampleBubble(skin,'今天去松月湖吗？',false,false),
        div('own',sampleBubble(skin,'好呀，等我带上新鱼竿，一起去看湖边的落日。',true,false)));
}
function previewSkin(pool,skin) {
    const sample=div('skinStage large',skinSample(pool,skin,true));
    for(const node of sample.querySelectorAll('.chat-bubble'))node.dataset.arriving='';
    for(const node of sample.querySelectorAll('.wallet-card-surface,.portrait-frame'))node.dataset.playFx='';
    modal(skin.name+' · '+skin.rarity,sample);
}

// 加载消息中心原脚本，使用内存 DOM 与模拟回执，不连接真实会话。
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const dir=join(__dirname,'..','ui','messages');
const typing='[小橘芽·疯狂敲字]';

function element(tag) {
    return {tag,children:[],dataset:{},
        append(...items){this.children.push(...items);},
        replaceChildren(...items){this.children=items;},
        setAttribute(name,value){this[name]=value;},
        querySelector(tag){return this.children.find(child=>child.tag===tag);}};
}
function harness() {
    const webview={addEventListener(){},postMessage(){}};
    const editor={isConnected:true,value:'',maxLength:2000,selectionStart:0,selectionEnd:0,focus(){},
        setRangeText(text,start,end){
            this.value=this.value.slice(0,start)+text+this.value.slice(end);
            this.selectionStart=this.selectionEnd=start+text.length;
        },
        dispatchEvent(e){this.oninput(e);}};
    const ctx=vm.createContext({editor,window:{chrome:{webview}},document:{createElement:element,getElementById:element},
        Event,crypto:{randomUUID:()=> 'a'.repeat(32)},c:{id:'g',kind:1,joinedSequence:7}});
    for(const script of ['common','emojis','chat'])
        vm.runInContext(readFileSync(join(dir,script+'.js'),'utf8'),ctx);
    vm.runInContext('current=c;draftInput=editor;afterSend=()=>{};',ctx);
    ctx.modal=(_,contents)=>{ctx.panel=contents;};
    ctx.dismiss=()=>{ctx.panel=null;};
    ctx.fail=err=>{throw err;};
    return ctx;
}

test('小橘芽面板按网页顺序列出 12 项，每项均有本地动图及静态图',()=>{
    const ctx=harness();
    ctx.emojiPanel(ctx.c);
    const choices=ctx.panel[1].children;
    const names='暗中观察 笑出眼泪 贴贴 好耶 委屈巴巴 累扁了 收到 气鼓鼓 吃瓜 晚安 拿捏了 疯狂敲字'.split(' ');
    assert.deepEqual(choices.map(b=>b.title),names);
    const sources=new Set();
    for(const tile of choices){
        const picture=tile.querySelector('picture'),img=picture.querySelector('img');
        const source=picture.querySelector('source');
        assert.equal(img.alt,'[小橘芽·'+tile.title+']');
        assert.equal(source.media,'not all');
        assert.match(source.srcset,/^emoji\/[a-z]+\.webp$/);
        sources.add(source.srcset);
        assert.equal(img.src,source.srcset.replace('.webp','-still.webp'));
        assert.ok(readFileSync(join(dir,source.srcset)).includes('ANMF'));
        assert.ok(!readFileSync(join(dir,img.src)).includes('ANMF'));
    }
    assert.equal(sources.size,12);
});

test('单发表情使用大图，混排保留 UTF-16 提及位置，摘要用静态图，陌生标记原样显示',()=>{
    const {textContent,emojiParts}=harness();
    const picture=textContent({body:typing}).querySelector('picture');
    assert.equal(picture.className,'superEmoji single');
    assert.equal(picture.querySelector('source').srcset,'emoji/typing.webp');
    assert.match(picture.querySelector('source').media,/prefers-reduced-motion: no-preference/);
    const prefix='🌱'+typing,body=prefix+'@橘子[小橘芽·贴贴]';
    const msg={body,mentions:[{start:prefix.length,length:3}]};
    const parts=textContent(msg).children;
    assert.equal(parts[0],'🌱');
    assert.equal(parts[1].className,'superEmoji inline');
    assert.equal(parts[2].tag,'mark');
    assert.equal(parts[2].children[0],'@橘子');
    assert.equal(parts[3].querySelector('img').alt,'[小橘芽·贴贴]');
    assert.equal(msg.body,body);
    assert.equal(emojiParts(typing)[0].querySelector('source'),undefined);
    const unknown='[小橘芽·未知][小橘芽·../外部]<img src=x>[小橘芽·好';
    assert.ok(emojiParts(unknown).every(x=>typeof x==='string'));
    assert.equal(emojiParts(unknown).join(''),unknown);
});

test('选中后只插入草稿，发送沿用普通文字与引用，超时保留预览并复用请求',async()=>{
    const ctx=harness(),requests=[];
    const {editor,c}=ctx;
    ctx.api=async(op,args)=>{
        requests.push(JSON.stringify({op,args}));
        if(requests.length===1)throw Error('timeout');
    };
    editor.value='甲乙丙';
    editor.selectionStart=1;
    editor.selectionEnd=2;
    const preview=ctx.draftPreview(editor);
    ctx.emojiPanel(c);
    await ctx.panel[1].children.at(-1).onclick();
    assert.equal(editor.value,'甲'+typing+'丙');
    assert.equal(preview.hidden,false);
    ctx.emojiPanel(c);
    await ctx.panel[0].children[0].onclick();
    assert.equal(new Set(ctx.panel[1].children.map(b=>b.children[0])).size,63);
    await ctx.panel[1].children[0].onclick();
    assert.equal(requests.length,0);
    const body='甲'+typing+'🌱丙';
    assert.equal(editor.value,body);
    vm.runInContext('quote={id:"m1"};',ctx);
    await assert.rejects(ctx.sendText(c),/timeout/);
    assert.equal(editor.value,body);
    assert.equal(preview.hidden,false);
    await ctx.sendText(c);
    assert.equal(requests.length,2);
    assert.equal(requests[0],requests[1]);
    assert.deepEqual(JSON.parse(requests[0]),{op:'send',args:{c:'g',body:{
        body,replyToMessageId:'m1',operationId:'a'.repeat(32),expectedJoinedSequence:7}}});
    assert.equal(editor.value,'');
    assert.equal(preview.hidden,true);
});

test('剩余长度不够时不截断表情，切换会话后旧面板不能修改新草稿',async()=>{
    const ctx=harness();
    ctx.draftPreview(ctx.editor);
    ctx.editor.value='字'.repeat(1999);
    ctx.emojiPanel(ctx.c);
    const tile=ctx.panel[1].children[0];
    await assert.rejects(tile.onclick(),/长度限制/);
    assert.equal(ctx.editor.value,'字'.repeat(1999));
    vm.runInContext('current={id:"other"};',ctx);
    await assert.rejects(tile.onclick(),/重新打开/);
});

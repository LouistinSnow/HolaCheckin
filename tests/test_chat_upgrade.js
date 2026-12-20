// 消息操作使用原始页面脚本和内存回执。绝不加载站点。
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
function harness(api=()=>{}) {
    const session={active:true,section:'chat',me:{userId:'mine'},chats:[]};
    let step=0;
    const ctx=vm.createContext({session,api,port:{postMessage(){}},nonce:()=>(++step).toString().padStart(32,'a'),
        requireThat:assert.ok,num:n=>String(n),TextEncoder,$:()=>null});
    for(const file of ['cards','games','media','conversation','chat'])
        vm.runInContext(readFileSync(join(__dirname,'..','ui','messages',file+'.js'),'utf8'),ctx);
    ctx.c={kind:1,id:'group',joinedSequence:3,members:[{userId:'mine',role:1}],myRole:1,messages:[],recalled:new Map()};
    vm.runInContext('current=c;',ctx);
    return ctx;
}
const instant=Date.now();
const message=(i,other={})=>({id:'m'+i,sequence:i,createdAt:new Date(instant-1000).toISOString(),senderId:'mine',...other});
test('撤回只限本人未满三分钟，排除红包、系统消息和禁言期',()=>{
    const {c,recallable}=harness();
    const m=message(1),start=Date.parse(m.createdAt);
    assert.equal(recallable(c,m,start+179999),true);
    assert.equal(recallable(c,m,start+180000),false);
    for(const extra of [{senderId:'someone'},{senderId:null},{recalledAt:'now'},{card:{kind:'chat.red-packet'}},
        {card:{kind:'group.silence'}}])assert.equal(recallable(c,{...m,...extra},instant),false);
    c.members[0].silencedUntil='9999-12-31T23:59:59Z';
    assert.equal(recallable(c,m,instant),false);
});
test('撤回断网只读核对，移除引用但保留独立转发记录',async()=>{
    const calls=[];
    const ctx=harness(async(op,args)=>{
        calls.push(op);
        if(op==='recall')throw Error('timeout');
        if(op==='item')return {id:args.m,recalledAt:'now',body:'已撤回'};
        return {conversations:[]};
    });
    const {c}=ctx;
    c.messages=[message(1,{body:'原文'}),message(2,{quote:{messageId:'m1',available:true,preview:'原文'}}),
        message(3,{card:{kind:'chat.forward-bundle',data:{items:[{body:'独立副本'}]}}})];
    ctx.session.active=false;
    await ctx.recallMessage(c,c.messages[0]);
    assert.deepEqual(calls,['recall','item']);
    assert.equal(c.messages[0].body,'已撤回');
    assert.equal(c.messages[1].quote.available,false);
    assert.equal(c.messages[2].card.data.items[0].body,'独立副本');
});
test('合并选择校验来源、可见类型、数量、时效和精确顺序',()=>{
    const {c,selectedMessages,bundleEligible}=harness();
    const rows=c.messages=Array.from({length:21},(_,i)=>message(i,{sequence:String(9007199254740991n+BigInt(i))}));
    const ids=rows.map(r=>r.id);
    const sorted=selectedMessages(c,c.id,ids.slice(0,20).reverse());
    assert.deepEqual([...sorted.map(m=>m.id)],ids.slice(0,20));
    assert.equal(selectedMessages(c,c.id,[ids[0]]).length,1);
    for(const selection of [[],ids,[ids[1],ids[1]],['absent']])assert.throws(()=>selectedMessages(c,c.id,selection));
    assert.throws(()=>selectedMessages(c,'another',[ids[0]]));
    c.recalled.set('m0',{});
    assert.throws(()=>selectedMessages(c,c.id,['m0']));
    assert.equal(bundleEligible(message(1,{card:{kind:'farm.visit',version:1}})),true);
    for(const extra of [{card:{kind:'chat.forward-bundle',version:1}},{card:{kind:'image',version:1}},
        {card:{kind:'group.poll',version:2}},{createdAt:'2020-01-01'},{senderId:null},{recalledAt:'now'}])
        assert.equal(bundleEligible(message(1,extra)),false);
});
test('合并超时重试保留原目标、顺序、附言及确认时入群序号',async()=>{
    const sent=[];
    const ctx=harness(async(op,args)=>{sent.push(JSON.stringify(args));if(sent.length===1)throw Error('timeout');});
    const body={sourceConversationId:'g',messageIds:['b','a'],note:'你好'};
    await assert.rejects(ctx.deliver('bundle','t',body,{kind:1,joinedSequence:4}));
    await ctx.deliver('bundle','t',body,{kind:1,joinedSequence:8});
    assert.equal(sent[0],sent[1]);
    assert.equal(JSON.parse(sent[0]).body.expectedJoinedSequence,4);
});
test('群成员权限、仅本人折叠与本人昵称',()=>{
    const {c,memberActions,hiddenMember}=harness();
    const other={userId:'other',role:0,hiddenByMe:true};
    c.members.push(other);
    assert.equal(memberActions(c,other).silence,true);
    assert.equal(hiddenMember(c,'other'),true);
    assert.equal(memberActions(c,c.members[0]).nickname,true);
    assert.equal(memberActions(c,c.members[0]).silence,false);
    assert.equal(memberActions(c,c.members[0]).hide,false);
    other.role=1;
    assert.equal(memberActions(c,other).silence,false);
    c.myRole=2;
    assert.equal(memberActions(c,other).nickname,true);
});
test('兼容实站鱼名字符串和外观编号、黄金作物以及棋局目标',()=>{
    const {gameInfo}=harness();
    const info=gameInfo('fishing.catch',{fish:'银鲫',appearance:{code:'crucian',rarity:'常见'},lengthMm:210,previousBestMm:175});
    assert.equal(info.code,'crucian');assert.equal(info.name,'银鲫');
    assert.match(info.detail,/常见.*210 mm.*175 mm/);
    assert.equal(gameInfo('farm.visit',{goldenCode:'tomato'}).code,'tomato');
    assert.equal(gameInfo('farm.visit',{},'我发现了黄金玉米').code,'corn');
    assert.match(gameInfo('snake.challenge',{target:30}).detail,/30 个苹果/);
    assert.match(gameInfo('minesweeper.challenge',{target:8.5}).detail,/8.5 秒/);
});
test('上传额度、单件限制、扩展名与空文件',()=>{
    const {validateFile}=harness();
    const q={limitCount:3,usedCount:2,usedBytes:9,limitBytes:16,maxFileBytes:6,maxImageBytes:4,filesEnabled:true,extensions:['txt']};
    const file={name:'一.TXT',size:6};
    validateFile(file,'file',q);
    for(const bad of [{size:0},{size:7},{name:'bad.exe'}])assert.throws(()=>validateFile({...file,...bad},'file',q));
    for(const bad of [{usedCount:3},{usedBytes:11},{filesEnabled:false}])assert.throws(()=>validateFile(file,'file',{...q,...bad}));
    assert.throws(()=>validateFile({size:5,type:'image/png'},'sticker',q));
});
test('附件上传成功后发送超时，原样重发卡片不重复上传',async()=>{
    for(const kind of ['file','image']){
        const calls=[];
        const ctx=harness(async(op,args)=>{
            calls.push({op,args:JSON.stringify(args)});
            if(op==='upload')return {mediaId:'x'};
            if(calls.length===2)throw Error('timeout');
            return true;
        });
        const t={kind,data:'data:abc,QQ==',operationId:'c'.repeat(32),note:'配文',replyToMessageId:null};
        await assert.rejects(ctx.transmitAttachment(ctx.c,t));
        await ctx.transmitAttachment(ctx.c,t);
        assert.deepEqual(calls.map(x=>x.op),['upload','card','card']);
        assert.equal(calls[1].args,calls[2].args);
        const body=JSON.parse(calls[1].args).body;
        assert.notEqual(body.operationId,t.operationId);
        if(kind==='file')assert.equal(body.data.uploadOperationId,t.operationId);
        else assert.equal(body.data.caption,'配文');
    }
});
test('图片上传未知时重用原字节、编号，收藏超时先查列表',async()=>{
    const calls=[];
    const ctx=harness(async(op,args)=>{
        calls.push([op,args]);
        if(calls.length===1||op==='sticker')throw Error('timeout');
        if(op==='stickers')return [{mediaId:'a'}];
        return {mediaId:'a'};
    });
    const t={kind:'sticker',data:'data:image/png;base64,eA==',operationId:'f'.repeat(32)};
    await assert.rejects(ctx.transmitAttachment(ctx.c,t));
    await ctx.transmitAttachment(ctx.c,t);
    assert.deepEqual(calls.map(x=>x[0]),['upload','upload','sticker','stickers']);
    assert.equal(calls[1][1].operationId,calls[0][1].operationId);
    assert.equal(calls[1][1].bytes,calls[0][1].bytes);
    assert.equal(calls[2][1].body.uploadOperationId,t.operationId);
});

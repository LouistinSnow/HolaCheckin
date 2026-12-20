// 运行打包宿主嵌入的同一份站点会话脚本。所有响应均为内存模拟。
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const source = readFileSync(join(__dirname, '../ui/session.js'), 'utf8');
const origin = 'https://example.invalid/sub';
const path = '/api/checkin/requests/45a0-abc';
async function query({userId='self', target=path, status=200}={}) {
    let calls = [], received;
    const session = vm.runInNewContext(source, {
        chrome:{webview:{postMessage: result => { received = result; }}},
        fetch: async (url, options) => {
            calls.push(url);
            assert.equal(options.method || 'GET', 'GET');
            assert.equal(options.credentials, 'same-origin');
            assert.equal(options.redirect, 'error');
            assert.equal(options.headers, undefined);
            if (url === origin + '/api/profiles/me') return {ok:true, json: async()=>({userId})};
            return {status, ok:status===200, json: async()=>({pending:true, succeeded:false})};
        },
    });
    await session({key:'n', origin, path:target, expected:'self', packet:false});
    return {received, calls};
}

test('登录账号相同才按原操作编号只读查单', async()=>{
    const {received, calls} = await query();
    assert.deepEqual(calls,[origin+'/api/profiles/me',origin+path]);
    assert.equal(received.data.pending,true);
    assert.equal(received.user,'self');
    assert.equal(received.key,'n');
});
test('网页登录与令牌不符时不查单', async()=>{
    const {received, calls}=await query({userId:'someone-else'});
    assert.equal(received.user,null);
    assert.equal(calls.length,1);
});
test('未找到回执、会话过期或非法路径时不重放', async()=>{
    for (const status of [401,403,404,429,503]) {
        const {received, calls}=await query({status});
        assert.equal(received.status,status);
        assert.equal(calls.length,2);
    }
    for(const target of [path+'/more',path+'?x=1',path+'/../quote','/api/checkin/requests']) {
        const {received, calls}=await query({target});
        assert.equal(received.status,400);
        assert.equal(calls.length,1);
    }
});

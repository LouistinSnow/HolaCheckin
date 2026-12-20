// 嵌入登录控件。仅回传业务结果，令牌和 Cookie 始终留在当前站点。
async ({key, origin, path, expected, packet, body}) => {
    const send = result => chrome.webview.postMessage({key, ...result});
    const options = {mode:'same-origin', credentials:'same-origin', cache:'no-store', redirect:'error'};
    const read = async url => {
        const response = await fetch(origin + url, options);
        if(!response.ok) throw response.status;
        return response.json();
    };
    try {
        const me = await read('/api/profiles/me');
        if(!me.userId || me.isSelf===false || me.userId!==expected) {
            return send(packet ? {status:401} : {user:null});
        }
        if(!packet) {
            const receipt = /^\/api\/checkin\/requests\/[a-zA-Z0-9_-]{1,120}$/.test(path);
            if(path && !path.startsWith('/api/profiles/') && !receipt) throw 400;
            return send({user:expected, data:path ? await read(path) : true});
        }
        const claim = /^\/api\/messaging\/conversations\/[\w-]+\/messages\/[\w-]+\/red-packet\/claim$/.test(path);
        const card = /^\/api\/messaging\/conversations\/[\w-]+\/cards$/.test(path);
        if(!(claim && body===null) && !(card && body?.kind==='chat.red-packet')) throw 400;
        const session = await read('/api/session');
        if(session.userId!==expected || !session.antiforgeryToken) throw 401;
        const headers = {'X-CSRF-TOKEN':session.antiforgeryToken};
        const request = {...options, method:claim?'PUT':'POST', headers};
        if(card) {
            headers['Content-Type']='application/json';
            request.body=JSON.stringify(body);
        }
        const response = await fetch(origin + path, request);
        if(card && response.status===204) return send({user:expected, data:true});
        if(claim && response.status===200) {
            const {amount} = await response.json();
            if(/^(?:[1-9]|1\d|20)$/.test(String(amount))) return send({user:expected, data:Number(amount)});
        }
        send({status:response.status, code:response.headers.get('X-Hola-Message-Error')});
    } catch(status) {
        send({status:Number(status)||0});
    }
}

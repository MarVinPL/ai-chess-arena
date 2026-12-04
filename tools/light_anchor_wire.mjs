/** Offline bounded wire codec, no network, signing or authorization.
 *  BigInt is mandatory for every wire integer. Never JSON.parse a number.
 *  The schema projection is checked against the frozen Python types in tests.
 */
import schema from "./light_anchor_wire_schema.json" with {type:"json"};
import {createHash, createPublicKey, verify as verifyEd25519} from "node:crypto";

const L = schema.limits;
const MAX_U64 = (1n << 64n) - 1n;
const own = (o,k) => Object.hasOwn(o,k);
const plain = x => x !== null && typeof x === "object" &&
    (Object.getPrototypeOf(x) === null || Object.getPrototypeOf(x) === Object.prototype);
const require = (condition, reason="invalid wire value") => {
    if (!condition) throw new WireError(reason);
};
export class WireError extends Error {}

function validUnicode(s) {
    return !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(s);
}
function quote(s) {
    require(typeof s === "string" && s.length <= L.string && validUnicode(s), "invalid string");
    let out = [], size=0;
    for (let i=0;i<s.length;) {
        let end=Math.min(i+65536,s.length);
        if (end<s.length && /[\uD800-\uDBFF]/.test(s[end-1])) end--;
        const piece=JSON.stringify(s.slice(i,end)).slice(1,-1)
            .replace(/[^\x00-\x7e]/g, c=>"\\u"+c.charCodeAt(0).toString(16).padStart(4,"0"));
        size+=piece.length;
        require(size<=L.string,"string bound");
        out.push(piece);i=end;
    }
    return '"'+out.join("")+'"';
}
// Python compares Unicode code points, not UTF-16 code units.
function compare(a,b) {
    let i=0,j=0;
    while(i<a.length && j<b.length) {
        const x=a.codePointAt(i),y=b.codePointAt(j);
        if(x!==y)return x-y;
        i+=x>65535?2:1;j+=y>65535?2:1;
    }
    return (a.length-i)-(b.length-j);
}
export function encode(value) {
    const out=[];let size=0,nodes=0;
    function add(s) {
        size+=s.length;require(size<=L.body,"body bound");out.push(s);
    }
    function visit(x,depth) {
        require(++nodes<=L.nodes,"node bound");
        if(x===null)add("null");
        else if(typeof x==="boolean")add(x?"true":"false");
        else if(typeof x==="bigint"){
            require(x>=0n && x<=MAX_U64,"uint64 bound");add(x.toString());
        } else if(typeof x==="string")add(quote(x));
        else if(Array.isArray(x)){
            require(depth<=L.depth && x.length<=L.array &&
                Reflect.ownKeys(x).length===x.length+1,"array bound or extra properties");
            add("[");
            for(let i=0;i<x.length;i++){
                const desc=Object.getOwnPropertyDescriptor(x,String(i));
                require(desc!==undefined && own(desc,"value"),"sparse array or accessor");
                if(i)add(",");visit(desc.value,depth+1);
            }
            add("]");
        } else if(plain(x)){
            const keys=Object.keys(x);
            require(depth<=L.depth && keys.length<=L.keys &&
                Reflect.ownKeys(x).length===keys.length,"object bound");
            require(keys.every(k=>validUnicode(k)),"invalid key");
            keys.sort(compare);add("{");
            keys.forEach((k,i)=>{
                const desc=Object.getOwnPropertyDescriptor(x,k);
                require(own(desc,"value"),"accessor forbidden");
                if(i)add(",");add(quote(k));add(":");visit(desc.value,depth+1);
            });
            add("}");
        } else throw new WireError("unsupported JSON value");
    }
    visit(value,1);return Buffer.from(out.join(""),"ascii");
}
export function decode(raw) {
    require(Buffer.isBuffer(raw) && raw.length>0 && raw.length<=L.body,"body bound");
    const s=raw.toString("latin1");
    require(!/[^\x00-\x7f]/.test(s),"ASCII wire required");
    let i=0,nodes=0;
    const special=/["\\\x00-\x1f\x7f]/g;
    const digits=/[0-9]+/y;
    function take(t){
        if(!s.startsWith(t,i))return false;
        i+=t.length;return true;
    }
    function string(){
        require(take('"'),"expected string");
        const start=i;special.lastIndex=start;let escaped=false;
        for(;;){
            const m=special.exec(s);
            require(m!==null && m.index-start<=L.string,"string bound or unterminated");
            if(m[0]==='"'){
                i=m.index+1;
                if(!escaped)return s.slice(start,m.index);
                let v;
                // Parse only a bounded string literal, never a JSON number.
                try {v=JSON.parse(s.slice(start-1,i));}
                catch {throw new WireError("invalid string escape");}
                require(typeof v==="string" && validUnicode(v),"invalid Unicode");
                require(quote(v)===s.slice(start-1,i),"noncanonical string");return v;
            }
            require(m[0]==='\\',"raw control in string");
            escaped=true;special.lastIndex=m.index+2;
        }
    }
    function value(depth){
        require(++nodes<=L.nodes,"node bound");
        if(take("{")){
            require(depth<=L.depth,"depth bound");
            const x=Object.create(null);let count=0,previous=null;
            if(!take("}"))for(;;){
                require(count++<L.keys,"object key bound");
                const k=string();
                require((previous===null || compare(previous,k)<0) && take(":"),
                    "duplicate/unsorted key or missing colon");
                previous=k;x[k]=value(depth+1);
                if(take("}"))break;
                require(take(","),"object separator");
            }
            return x;
        }
        if(take("[")){
            require(depth<=L.depth,"depth bound");
            const x=[];
            if(!take("]"))for(;;){
                require(x.length<L.array,"array bound");x.push(value(depth+1));
                if(take("]"))break;
                require(take(","),"array separator");
            }
            return x;
        }
        if(s[i]==='"')return string();
        if(take("true"))return true;
        if(take("false"))return false;
        if(take("null"))return null;
        digits.lastIndex=i;
        const m=digits.exec(s);
        require(m!==null && m[0].length<=20,"invalid integer");
        require(m[0].length===1 || m[0][0]!=="0","leading zero");
        i=digits.lastIndex;const n=BigInt(m[0]);require(n<=MAX_U64,"uint64 bound");return n;
    }
    const result=value(1);
    require(i===s.length,"trailing wire data");
    return result;
}
const hex=(x,n)=>typeof x==="string" && x.length===n && !/[^0-9a-f]/.test(x);
const uuid=x=>typeof x==="string" && x.length===36 &&
    /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(x) &&
    x!=="00000000-0000-0000-0000-000000000000";
const ref=name=>({ref:name});
const obj=fields=>({fields});
const signed=name=>({signed:name});
const nullable=spec=>({nullable:spec});
export function archiveBytes(text){
    require(typeof text==="string" && text.length>0 &&
        text.length<=4*Math.ceil(L.archive/3),"archive encoded bound");
    // Node's decoder accepts aliases; exact re-encoding rejects them.
    const raw=Buffer.from(text,"base64");
    require(raw.length>0 && raw.length<=L.archive && raw.toString("base64")===text,
        "noncanonical archive or archive bound");
    return raw;
}
function typed(x,s,parent=null){
    if(typeof s==="string"){
        switch(s){
        case "string":require(typeof x==="string");break;
        case "uint":require(typeof x==="bigint" && x>=0n && x<=MAX_U64);break;
        case "bool":require(typeof x==="boolean");break;
        case "uuid":require(uuid(x),"invalid UUID");break;
        case "nonzero_hex64":require(hex(x,64) && x!=="0".repeat(64));break;
        case "hex40":case "hex64":case "hex128":
            require(hex(x,Number(s.slice(3))),"invalid hex");break;
        case "archive":archiveBytes(x);break;
        default:throw new WireError("unknown scalar schema");
        }
    } else if(own(s,"ref")){
        require(own(schema.types,s.ref),"unknown type");typed(x,schema.types[s.ref]);
    } else if(own(s,"nullable")){if(x!==null)typed(x,s.nullable);}
    else if(own(s,"enum"))require(typeof x==="string" && s.enum.includes(x),"invalid enum");
    else if(own(s,"uint_max"))require(typeof x==="bigint" && x>=0n && x<=BigInt(s.uint_max),"typed integer bound");
    else if(own(s,"ascii_bytes"))require(typeof x==="string" && x.length<=s.ascii_bytes && !/[^\x00-\x7f]/.test(x),"output bound");
    else if(own(s,"literal"))require(x===BigInt(s.literal),"invalid protocol");
    else if(own(s,"array")){
        require(Array.isArray(x) && x.length<=s.max,"typed array bound");
        x.forEach(item=>typed(item,s.array));
    } else if(own(s,"tuple")){
        require(Array.isArray(x) && x.length===s.tuple.length,"tuple shape");
        x.forEach((item,i)=>typed(item,s.tuple[i]));
    } else if(own(s,"signed"))typed(x,obj({body:ref(s.signed),signature_hex:"hex128"}));
    else if(own(s,"request_payload"))
        typed(x,ref({read:"ReadPayload",begin:"BeginPayload",commit:"CommitPayload"}[parent.method]));
    else if(own(s,"response_receipt")){
        const {status,method,reason}=parent;
        if(status==="refused")require(x===null && reason!==null,"invalid refusal");
        else {
            require(reason===null && {read:"readback",begin:"pending",commit:"committed"}[method]===status,
                "response status/method");
            const types={readback:obj({intent:nullable(signed("Intent")),
                pending:nullable(signed("PendingReceipt")),final:nullable(signed("FinalReceipt"))}),
                pending:obj({intent:signed("Intent"),pending:signed("PendingReceipt")}),
                committed:obj({final:signed("FinalReceipt")})};
            typed(x,types[status]);
        }
    } else if(own(s,"fields")){
        require(plain(x) && Object.keys(x).length===Object.keys(s.fields).length &&
            Object.keys(s.fields).every(k=>own(x,k)),"exact fields required");
        for(const [k,v] of Object.entries(s.fields))
            if(!own(v,"request_payload") && !own(v,"response_receipt"))typed(x[k],v,x);
        for(const [k,v] of Object.entries(s.fields))
            if(own(v,"request_payload") || own(v,"response_receipt"))typed(x[k],v,x);
        if(own(s,"max_bytes"))require(encode(x).length<=s.max_bytes,"typed byte bound");
    } else throw new WireError("unknown schema");
}
export function encodeTyped(kind,value){
    const raw=encode(value);typed(value,ref(kind));return raw;
}
export function decodeTyped(kind,raw){
    const value=decode(raw);typed(value,ref(kind));return value;
}
function keyset(keys){
    require(plain(keys) && Object.keys(keys).length===4 &&
        ["owner","observer","storage","anchor"].every(k=>own(keys,k)&&hex(keys[k],64)&&keys[k]!=="0".repeat(64)) &&
        new Set(Object.values(keys)).size===4,"independent distinct enrolled keys required");
}
const sha256=raw=>createHash("sha256").update(raw).digest("hex");
function bodyBytes(raw,signature){
    const prefix=Buffer.from('{"body":',"ascii");
    const suffix=Buffer.from(',"signature_hex":"'+signature+'"}',"ascii");
    require(raw.subarray(0,prefix.length).equals(prefix) &&
        raw.subarray(raw.length-suffix.length).equals(suffix),"envelope bytes");
    return raw.subarray(prefix.length,raw.length-suffix.length);
}
function verifyObject(kind,envelope,keys,raw=null){
    require(own(schema.signatures,kind),"unsupported signature domain");
    typed(envelope,signed(kind));
    const {role,domain}=schema.signatures[kind];
    const publicKey=createPublicKey({key:Buffer.concat([
        Buffer.from("302a300506032b6570032100","hex"),Buffer.from(keys[role],"hex")]),
        format:"der",type:"spki"});
    require(verifyEd25519(null,Buffer.concat([Buffer.from(domain+"\0","ascii"),
        raw===null?encode(envelope.body):bodyBytes(raw,envelope.signature_hex)]),publicKey,Buffer.from(envelope.signature_hex,"hex")),
        "signature verification failed");
    nested(envelope.body,ref(kind),keys);
    return envelope.body;
}
function nested(x,s,keys,parent=null){
    if(typeof s==="string")return;
    if(own(s,"signed"))verifyObject(s.signed,x,keys);
    else if(own(s,"ref"))nested(x,schema.types[s.ref],keys);
    else if(own(s,"nullable")){if(x!==null)nested(x,s.nullable,keys);}
    else if(own(s,"array"))x.forEach(v=>nested(v,s.array,keys));
    else if(own(s,"tuple"))x.forEach((v,i)=>nested(v,s.tuple[i],keys));
    else if(own(s,"request_payload"))
        nested(x,ref({read:"ReadPayload",begin:"BeginPayload",commit:"CommitPayload"}[parent.method]),keys);
    else if(own(s,"response_receipt")){
        if(x!==null)for(const [k,v] of Object.entries(x))
            if(v!==null)verifyObject({intent:"Intent",pending:"PendingReceipt",final:"FinalReceipt"}[k],v,keys);
    } else if(own(s,"fields")){
        for(const [k,v] of Object.entries(s.fields))nested(x[k],v,keys,x);
        if(s===schema.types.Event){
            require((x.seal===null)===(x.seal_signature_hex===null),"seal/signature mismatch");
            if(x.seal!==null)verifyObject("Seal",{body:x.seal,signature_hex:x.seal_signature_hex},keys);
        }
    }
}
export function verifyProof(kind,raw,keys){
    require(kind==="PendingProof" || kind==="StageProof","unsupported proof");
    keyset(keys);const value=decodeTyped(kind,raw);
    const p=kind==="PendingProof"?value:value.pending;
    for(const [field,sig,typ] of [["remote","remote_sig","RemoteHead"],
        ["local","local_sig","LocalReadback"],["pending","pending_sig","PendingReceipt"],
        ["intent","intent_sig","Intent"]])
        verifyObject(typ,{body:p[field],signature_hex:p[sig]},keys);
    if(kind==="StageProof")for(const [field,typ] of [["stage","StageReceipt"],["view","View"]])
        verifyObject(typ,{body:value[field],signature_hex:value[field+"_sig"]},keys);
    return value;
}
export function verifySigned(kind,raw,keys){
    keyset(keys);return verifyObject(kind,decode(raw),keys,raw);
}
export function verifyRequest(raw,keys,{method,store_id}){
    const body=verifySigned("WireRequest",raw,keys);
    require(body.method===method && body.store_id===store_id,"request binding");
    if(method==="begin" || method==="commit"){
        const p=body.payload;
        require(p.old_journal.store_id===store_id &&
            (p.base_archive_b64===null)===(p.old_journal.revision===0n),"archive genesis/store binding");
        if(method==="begin"){
            require((p.operation==="reserve")===(p.event===null),"operation/event binding");
            require((p.final_observation!==null)===(p.event!==null && p.event.body.kind==="cleaned"),
                "final observation binding");
        }
    }
    return body;
}
export function verifyResponse(raw,requestRaw,keys,expected){
    const request=verifyRequest(requestRaw,keys,expected);
    const body=verifySigned("WireResponse",raw,keys);
    require(["method","store_id","request_id","read_challenge"].every(k=>body[k]===request[k]) &&
        body.request_sha256===sha256(encode(request)) &&
        body.head.store_id===expected.store_id && body.head.current.store_id===expected.store_id,"response binding");
    const digest=x=>sha256(encode(x));
    const binding=Object.fromEntries(["store_id","request_id","read_challenge","boot_id",
        "writer_epoch","method","expected_serial","expected_head_sha256"].map(k=>[k,request[k]]));
    binding.request_sha256=body.request_sha256;
    if(body.status==="pending"){
        const p=body.receipt.pending.body,i=body.receipt.intent.body;
        require(encode(p.begin_request).equals(encode(binding)) &&
            p.previous_head_sha256===request.expected_head_sha256 &&
            p.pending_head_sha256===digest(body.head) && p.pending_serial===body.head.serial &&
            p.intent_sha256===body.head.pending_sha256 && p.intent_sha256===digest(i),"pending response binding");
    } else if(body.status==="committed"){
        const f=body.receipt.final.body;
        require(encode(f.commit_request).equals(encode(binding)) &&
            f.pending_head_sha256===request.expected_head_sha256 &&
            f.committed_head_sha256===digest(body.head) && f.committed_serial===body.head.serial &&
            body.head.pending_sha256==="0".repeat(64),"final response binding");
    }
    return body;
}

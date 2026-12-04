/** Test runner for fabricated Python reference vectors only. */
import fs from "node:fs";
import path from "node:path";
import {createHash} from "node:crypto";
import * as wire from "../tools/light_anchor_wire.mjs";
const directory=process.argv[2];
const {vectors,keys}=JSON.parse(fs.readFileSync(path.join(directory,"index.json"),"utf8"));
// Direct encoder must not coerce Numbers or discard unexpected JS fields.
for(const value of [1,1.5,-1n,1n<<64n,undefined,"\ud800",
    Object.assign([1n],{extra:true}),Array(1),
    Object.defineProperty([1n],"0",{get(){return 1n;}}),
    Object.defineProperty({},"a",{get(){return 1n;},enumerable:true})]){
    let refused=false;
    try{wire.encode(value);}catch(e){if(!(e instanceof wire.WireError))throw e;refused=true;}
    if(!refused)throw Error("invalid direct encoder input accepted");
}
let accepted=0,rejected=0,maxBytes=0;
for(const item of vectors){
    const raw=fs.readFileSync(path.join(directory,item.file));
    const keyset=item.keys??keys;
    let value;
    try {
        if(item.mode==="raw")value=wire.decode(raw);
        else if(item.mode==="typed")value=wire.decodeTyped(item.kind,raw);
        else if(item.mode==="signed")value=wire.verifySigned(item.kind,raw,keyset);
        else if(item.mode==="proof")value=wire.verifyProof(item.kind,raw,keyset);
        else if(item.mode==="request")value=wire.verifyRequest(raw,keyset,item.expected);
        else if(item.mode==="response")value=wire.verifyResponse(raw,
            fs.readFileSync(path.join(directory,item.request)),keyset,item.expected);
        else if(item.mode==="request_v2")value=wire.verifyRequestV2(raw,keyset,item.expected);
        else if(item.mode==="response_v2")value=wire.verifyResponseV2(raw,
            fs.readFileSync(path.join(directory,item.request)),keyset,item.expected);
        else throw Error("unknown test mode");
    } catch(e){
        if(!item.accept && e instanceof wire.WireError){rejected++;continue;}
        throw Error(item.label+": "+e.stack);
    }
    if(!item.accept)throw Error(item.label+": malformed value accepted");
    const canonical=wire.encode(value);
    if(createHash("sha256").update(canonical).digest("hex")!==item.body_sha256)
        throw Error(item.label+": Python/JS bytes differ");
    if(item.mode==="typed" && !wire.encodeTyped(item.kind,value).equals(raw))
        throw Error(item.label+": typed encode");
    if(!wire.encode(wire.decode(raw)).equals(raw))throw Error(item.label+": roundtrip");
    accepted++;maxBytes=Math.max(maxBytes,raw.length);
}
console.log(JSON.stringify({accepted,rejected,maxBytes,rss:process.resourceUsage().maxRSS}));

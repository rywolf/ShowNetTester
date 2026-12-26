// Tests the LTC encoder and decoder that live in src/ui.html.   Run:  node tests/test_ltc.js
const fs=require('fs'),path=require('path'),vm=require('vm');
const html=fs.readFileSync(path.join(__dirname,'..','src','ui.html'),'utf8');
const core=html.split('/*LTC-CORE-BEGIN*/')[1].split('/*LTC-CORE-END*/')[0];
vm.runInThisContext('const clamp=(v,a,b)=>v<a?a:v>b?b:v;\n'+core);
function run(rateId, sr, startTc, nFrames, noise){
  const r=LTC_RATES.find(x=>x.id===rateId), spf=sr/r.real, st={level:1};
  const f0=tcToFrames(...startTc, r.fps, r.df); const got=[];
  const dec=new LtcDecoder(sr, fr=>got.push(fr));
  // leading silence + noise
  dec.feed(new Float32Array(500));
  for(let N=0;N<nFrames;N++){const tc=framesToTc(f0+N,r.fps,r.df);
    const s=ltcRender(ltcBits(tc[0],tc[1],tc[2],tc[3],r.df,r.fps===25,[1,2,3,4,5,6,7,8]),N,spf,st,0.5);
    if(noise) for(let i=0;i<s.length;i++) s[i]+= (Math.random()-0.5)*noise;
    // feed in odd chunk sizes
    for(let o=0;o<s.length;o+=777) dec.feed(s.subarray(o,Math.min(s.length,o+777)));}
  let ok=got.length>=nFrames-3, seqOk=true;
  for(let i=1;i<got.length;i++){const a=got[i-1],b=got[i];
    const day=tcToFrames(23,59,59,r.fps-1,r.fps,r.df)+1; if(tcToFrames(b.h,b.m,b.s,b.f,r.fps,r.df)!==(tcToFrames(a.h,a.m,a.s,a.f,r.fps,r.df)+1)%day) seqOk=false;}
  const first=got[0], last=got[got.length-1];
  const exp=framesToTc(f0+nFrames-2,r.fps,r.df);
  const lastOk= last && last.h===exp[0]&&last.m===exp[1]&&last.s===exp[2]&&last.f===exp[3] && last.df===r.df;
  const fps= last? last.fps:0; const fpsOk=Math.abs(fps-r.real)<0.05;
  const ub= last && last.user.join('')==='12345678';
  console.log((ok&&seqOk&&lastOk&&fpsOk&&ub?'PASS':'FAIL'), rateId, sr, 'decoded',got.length+'/'+nFrames, 'last',last&&tcString([last.h,last.m,last.s,last.f],last.df),'fps',fps.toFixed(3), {seqOk,lastOk,fpsOk,ub});
}
run('25',48000,[10,0,0,0],100,0);
run('30',48000,[1,0,0,0],100,0);
run('24',44100,[23,59,58,0],60,0.1);
run('29.97df',48000,[0,0,59,20],80,0.15);   // crosses the minute: frames ;00 and ;01 are skipped
run('23.976',96000,[1,2,3,4],50,0.05);
run('30df',44100,[0,9,59,25],40,0);        // 10th minute: no drop
run('60',48000,[1,0,0,0],60,0.05);
run('59.94df',48000,[0,0,59,20],80,0.1);
run('120',48000,[2,0,0,0],40,0);
run('50',44100,[10,0,0,0],50,0);
{const r=LTC_RATES.find(x=>x.id==='59.94df');const a=hiTc(tcToFrames(0,1,0,2,30,true),0,r),b=hiTc(tcToFrames(0,1,0,2,30,true)-1,1,r);console.log(a.join(':')==='0:1:0:4'&&b.join(':')==='0:0:59:59'?'PASS':'FAIL','59.94 drop-frame picture count skips ;00 to ;03',a.join(':'),b.join(':'));}
// conversions round trip
let bad=0; for(const df of [false,true]) for(let n=0;n<30*3600*3;n+=997){const t=framesToTc(n,30,df); if(tcToFrames(t[0],t[1],t[2],t[3],30,df)!==n) bad++; if(df && t[3]<2 && t[2]===0 && t[1]%10!==0) bad++;}
console.log(bad?'FAIL':'PASS','timecode round trip, drop-frame never shows frames 0/1 at a dropped minute');
// parity: even number of zeros
let pb=0; for(let f=0;f<30;f++){const b=ltcBits(12,34,56,f,false,false); let z=0; b.forEach(x=>z+=x?0:1); if(z%2) pb++;} console.log(pb?'FAIL':'PASS','polarity correction');

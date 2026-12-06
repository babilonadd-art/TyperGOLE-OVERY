interface Env {
  DB: D1Database;
  CHAT_ROOM: DurableObjectNamespace;
  ADMIN_EMAIL: string;
  ADMIN_PASSWORD: string;
  SESSION_SECRET: string;
  FEED_PUBLISH_TOKEN: string;
  SESSION_TTL_SECONDS?: string;
  INVITE_TTL_SECONDS?: string;
  APP_NAME?: string;
  BREVO_API_KEY?: string;
  MAIL_FROM?: string;
}
type Claims = { sub: string; email: string; role: "admin" | "member"; exp: number; device_id?: string };
const encoder = new TextEncoder();
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store",
    "access-control-allow-origin": "*", "access-control-allow-headers": "authorization,content-type",
    "access-control-allow-methods": "GET,POST,OPTIONS" }
});
const b64 = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes)).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
const unb64 = (s: string) => Uint8Array.from(atob(s.replace(/-/g,"+").replace(/_/g,"/") + "=".repeat((4-s.length%4)%4)), c=>c.charCodeAt(0));
const random = (n=32) => { const a=new Uint8Array(n); crypto.getRandomValues(a); return b64(a); };
const sha = async (s:string) => b64(new Uint8Array(await crypto.subtle.digest("SHA-256",encoder.encode(s))));
async function passwordHash(password:string,salt:string) {
  const key=await crypto.subtle.importKey("raw",encoder.encode(password),"PBKDF2",false,["deriveBits"]);
  const bits=await crypto.subtle.deriveBits({name:"PBKDF2",salt:unb64(salt),iterations:150000,hash:"SHA-256"},key,256);
  return b64(new Uint8Array(bits));
}
async function sign(payload:Claims,secret:string) {
  const head=b64(encoder.encode(JSON.stringify({alg:"HS256",typ:"JWT"})));
  const body=b64(encoder.encode(JSON.stringify(payload)));
  const key=await crypto.subtle.importKey("raw",encoder.encode(secret),{name:"HMAC",hash:"SHA-256"},false,["sign"]);
  const sig=await crypto.subtle.sign("HMAC",key,encoder.encode(head+"."+body));
  return head+"."+body+"."+b64(new Uint8Array(sig));
}
async function auth(req:Request,env:Env):Promise<Claims|null> {
  const token=req.headers.get("authorization")?.replace(/^Bearer\s+/i,"");
  if(!token || !env.SESSION_SECRET) return null;
  try {
    const [h,p,s]=token.split(".");
    const key=await crypto.subtle.importKey("raw",encoder.encode(env.SESSION_SECRET),{name:"HMAC",hash:"SHA-256"},false,["verify"]);
    const ok=await crypto.subtle.verify("HMAC",key,unb64(s),encoder.encode(h+"."+p));
    if(!ok) return null;
    const c=JSON.parse(new TextDecoder().decode(unb64(p))) as Claims;
    if(c.exp<=Date.now()/1000) return null;
    const account=await env.DB.prepare("SELECT active FROM users WHERE id=?").bind(c.sub).first<any>();
    if(!account || account.active!==1 || !c.device_id) return null;
    const device=await env.DB.prepare("SELECT 1 AS ok FROM user_devices WHERE user_id=? AND device_id=? AND revoked_at IS NULL").bind(c.sub,c.device_id).first<any>();
    if(!device) return null;
    return c;
  } catch { return null; }
}
async function issue(email:string,role:"admin"|"member",env:Env,id?:string,deviceId?:string) {
  const ttl=Number(env.SESSION_TTL_SECONDS||604800);
  return sign({sub:id||email.toLowerCase(),email,role,exp:Math.floor(Date.now()/1000)+ttl,...(deviceId?{device_id:deviceId}:{})},env.SESSION_SECRET);
}
async function registerDevice(req:Request,env:Env,userId:string,deviceId:string,deviceName:string):Promise<{ok:boolean;message?:string}> {
  const now=new Date();
  const stamp=now.toISOString();
  const country=(req as any).cf?.country?.toString()?.toUpperCase()||"";
  const agent=(req.headers.get("user-agent")||"Android app").slice(0,160);
  const existing=await env.DB.prepare("SELECT last_country,last_seen_at,revoked_at FROM user_devices WHERE user_id=? AND device_id=?").bind(userId,deviceId).first<any>();
  if(existing && !existing.revoked_at) {
    const prior=Date.parse(existing.last_seen_at||"");
    if(country && existing.last_country && country!==existing.last_country && Number.isFinite(prior) && now.getTime()-prior<30*60*1000) {
      await env.DB.prepare("INSERT INTO security_events (user_id,event_type,details) VALUES (?,'suspicious_country_change',?)").bind(userId,JSON.stringify({from:existing.last_country,to:country,device:deviceName})).run();
    }
    await env.DB.prepare("UPDATE user_devices SET device_name=?,last_seen_at=?,last_country=?,user_agent=? WHERE user_id=? AND device_id=? AND revoked_at IS NULL").bind(deviceName,stamp,country,agent,userId,deviceId).run();
    return {ok:true};
  }
  const recent=await env.DB.prepare("SELECT device_id,last_seen_at,last_country FROM user_devices WHERE user_id=? AND revoked_at IS NULL ORDER BY last_seen_at DESC LIMIT 1").bind(userId).first<any>();
  if(recent && country && recent.last_country && country!==recent.last_country) {
    const last=Date.parse(recent.last_seen_at||"");
    if(Number.isFinite(last) && now.getTime()-last<30*60*1000) {
      await env.DB.prepare("INSERT INTO security_events (user_id,event_type,details) VALUES (?,'suspicious_sharing',?)").bind(userId,JSON.stringify({from:recent.last_country,to:country,device:deviceName})).run();
    }
  }
  const count=await env.DB.prepare("SELECT COUNT(*) AS count FROM user_devices WHERE user_id=? AND revoked_at IS NULL").bind(userId).first<any>();
  if(Number(count?.count||0)>=2) {
    await env.DB.prepare("INSERT INTO security_events (user_id,event_type,details) VALUES (?,'device_limit_exceeded',?)").bind(userId,JSON.stringify({device:deviceName,country})).run();
    return {ok:false,message:"Osiągnięto limit 2 urządzeń. Zaloguj się na jednym z zapisanych urządzeń, otwórz Bezpieczeństwo i usuń stare urządzenie."};
  }
  if(recent) {
    await env.DB.prepare("INSERT INTO security_events (user_id,event_type,details) VALUES (?,'new_device_login',?)").bind(userId,JSON.stringify({device:deviceName,country})).run();
  }
  if(existing) {
    await env.DB.prepare("UPDATE user_devices SET device_name=?,user_agent=?,last_country=?,first_seen_at=?,last_seen_at=?,revoked_at=NULL WHERE user_id=? AND device_id=?").bind(deviceName,agent,country,stamp,stamp,userId,deviceId).run();
  } else {
    await env.DB.prepare("INSERT INTO user_devices (user_id,device_id,device_name,user_agent,last_country,first_seen_at,last_seen_at) VALUES (?,?,?,?,?,?,?)").bind(userId,deviceId,deviceName,agent,country,stamp,stamp).run();
  }
  return {ok:true};
}
async function body(req:Request) { try { return await req.json() as Record<string,unknown>; } catch { return {}; } }
function validEmail(v:unknown):v is string { return typeof v==="string" && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v) && v.length<=254; }

async function sendVerificationEmail(env:Env,to:string,link:string):Promise<boolean> {
  if(!env.BREVO_API_KEY || !env.MAIL_FROM) return false;
  const response=await fetch("https://api.brevo.com/v3/smtp/email",{method:"POST",headers:{"accept":"application/json","api-key":env.BREVO_API_KEY,"content-type":"application/json"},body:JSON.stringify({sender:{name:"BTTS",email:env.MAIL_FROM},to:[{email:to}],subject:"Potwierdź adres e-mail — BTTS",textContent:"Aby aktywować konto BTTS, otwórz link: "+link+"\nLink jest ważny przez 24 godziny.",htmlContent:`<div style="font-family:Arial,sans-serif;background:#090909;color:#fff;padding:28px;border-radius:14px"><h1 style="color:#e32636">BTTS</h1><p>Dziękujemy za rejestrację.</p><p>Potwierdź adres e-mail, aby aktywować konto.</p><p><a href="${link}" style="display:inline-block;background:#e32636;color:#fff;padding:14px 22px;text-decoration:none;border-radius:8px;font-weight:bold">POTWIERDŹ E-MAIL</a></p><p style="color:#aaa;font-size:12px">Link jest ważny przez 24 godziny. Jeśli to nie Ty zakładałeś konto, zignoruj tę wiadomość.</p></div>`})});
  if(!response.ok) console.error("Brevo email error",response.status,(await response.text()).slice(0,500));
  return response.ok;
}
async function handle(req:Request,env:Env):Promise<Response> {
  if(req.method==="OPTIONS") return new Response(null,{status:204,headers:{"access-control-allow-origin":"*","access-control-allow-headers":"authorization,content-type","access-control-allow-methods":"GET,POST,OPTIONS"}});
  const url=new URL(req.url), path=url.pathname;
  if(req.method==="GET" && path==="/health") return json({ok:true,service:"BTTS DUBLE API"});
  if(req.method==="GET" && path==="/diagnostics/config") return json({
    service:"BTTS DUBLE API",
    admin_email_configured:Boolean((env.ADMIN_EMAIL||"").trim()),
    admin_password_configured:Boolean(env.ADMIN_PASSWORD),
    session_secret_configured:Boolean((env.SESSION_SECRET||"").trim()),
    d1_bound:Boolean(env.DB),
    feed_publish_token_configured:Boolean((env.FEED_PUBLISH_TOKEN||"").trim())
  });
  if(req.method==="POST" && path==="/auth/login") {
    const b=await body(req), email=String(b.email||"").trim().toLowerCase(), password=String(b.password||"");
    if(!validEmail(email)||password.length<8) return json({error:"Nieprawidłowy e-mail lub hasło."},400);
    const adminEmail=(env.ADMIN_EMAIL||"").trim().toLowerCase();
    const missingConfig=[
      ...(!adminEmail?["ADMIN_EMAIL"]:[]),
      ...(!env.ADMIN_PASSWORD?["ADMIN_PASSWORD"]:[]),
      ...(!(env.SESSION_SECRET||"").trim()?["SESSION_SECRET"]:[])
    ];
    if(missingConfig.length) {
      console.error("BTTS DUBLE: missing administrator configuration:",missingConfig.join(", "));
      return json({error:"Niepełna konfiguracja administratora: "+missingConfig.join(", ")},503);
    }
    if(email===adminEmail && password===env.ADMIN_PASSWORD) {
      const deviceId=String(b.device_id||"");
      const deviceName=String(b.device_name||"Android").replace(/[<>\\u0000-\\u001F]/g,"").trim().slice(0,60)||"Android";
      if(!/^[a-f0-9]{32}$/i.test(deviceId)) return json({error:"Zaktualizuj aplikację, aby zabezpieczyć to urządzenie."},400);
      let admin=await env.DB.prepare("SELECT id,role FROM users WHERE email=? COLLATE NOCASE").bind(email).first<any>();
      if(admin && admin.role!=="admin") return json({error:"Konflikt konfiguracji konta administratora."},409);
      if(!admin) {
        const id="admin-"+random(16), salt=random(16), pwh=await passwordHash(random(32),salt);
        await env.DB.prepare("INSERT OR IGNORE INTO users (id,email,password_salt,password_hash,role) VALUES (?,?,?,?,'admin')").bind(id,email,salt,pwh).run();
        admin=await env.DB.prepare("SELECT id,role FROM users WHERE email=? COLLATE NOCASE").bind(email).first<any>();
      }
      const enrolled=await registerDevice(req,env,admin.id,deviceId,deviceName);
      if(!enrolled.ok) return json({error:enrolled.message},403);
      await env.DB.prepare("UPDATE users SET last_login_at=? WHERE id=?").bind(new Date().toISOString(),admin.id).run();
      const token=await issue(email,"admin",env,admin.id,deviceId);
      return json({token,user:{email,role:"admin"}});
    }
    const u=await env.DB.prepare("SELECT id,email,password_salt,password_hash,role,active,email_verified FROM users WHERE email=? COLLATE NOCASE").bind(email).first<any>();
    if(!u||u.active!==1||await passwordHash(password,u.password_salt)!==u.password_hash) return json({error:"Nieprawidłowy e-mail lub hasło."},401);
    if(Number(u.email_verified??1)!==1) return json({error:"Potwierdź adres e-mail. Sprawdź skrzynkę odbiorczą i folder SPAM."},403);
    const deviceId=String(b.device_id||"");
    const deviceName=String(b.device_name||"Android").replace(/[<>\\u0000-\\u001F]/g,"").trim().slice(0,60)||"Android";
    if(!/^[a-f0-9]{32}$/i.test(deviceId)) return json({error:"Nie udało się rozpoznać tego urządzenia. Zaktualizuj aplikację i spróbuj ponownie."},400);
    const enrolled=await registerDevice(req,env,u.id,deviceId,deviceName);
    if(!enrolled.ok) return json({error:enrolled.message},403);
    await env.DB.prepare("UPDATE users SET last_login_at=? WHERE id=?").bind(new Date().toISOString(),u.id).run();
    return json({token:await issue(u.email,u.role,env,u.id,deviceId),user:{email:u.email,role:u.role}});
  }
  if(req.method==="POST" && path==="/auth/register") {
    const b=await body(req), email=String(b.email||"").trim().toLowerCase(), password=String(b.password||"");
    if(!validEmail(email)||password.length<10||password.length>256) return json({error:"Podaj prawidłowy e-mail i hasło mające co najmniej 10 znaków."},400);
    if(email===(env.ADMIN_EMAIL||"").trim().toLowerCase()) return json({error:"Ten adres jest zarezerwowany dla administratora."},409);
    if(!env.BREVO_API_KEY || !validEmail(env.MAIL_FROM)) return json({error:"Rejestracja e-mail nie jest jeszcze skonfigurowana. Administrator musi dokończyć konfigurację wysyłki wiadomości."},503);
    const ip=(req as any).cf?.connectingIp || req.headers.get("cf-connecting-ip") || "unknown";
    const ipHash=await sha(String(ip));
    const attempts=await env.DB.prepare("SELECT COUNT(*) AS n FROM registration_attempts WHERE ip_hash=? AND created_at>=strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 hour')").bind(ipHash).first<any>();
    if(Number(attempts?.n||0)>=5) return json({error:"Za dużo prób rejestracji. Spróbuj ponownie za godzinę."},429);
    await env.DB.prepare("INSERT INTO registration_attempts (ip_hash) VALUES (?)").bind(ipHash).run();
    await env.DB.prepare("DELETE FROM registration_attempts WHERE created_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 day')").run();
    let user=await env.DB.prepare("SELECT id,active,email_verified FROM users WHERE email=? COLLATE NOCASE").bind(email).first<any>();
    if(user && Number(user.email_verified??1)===1) return json({message:"Jeśli adres można zarejestrować, wysłaliśmy wiadomość z linkiem potwierdzającym. Sprawdź też SPAM."},202);
    let userId=String(user?.id||"");
    if(!user) {
      const salt=random(16), pwh=await passwordHash(password,salt);
      userId=random(16);
      try {
        await env.DB.prepare("INSERT INTO users (id,email,password_salt,password_hash,role,active,email_verified) VALUES (?,?,?,?,'member',1,0)").bind(userId,email,salt,pwh).run();
      } catch { return json({error:"Nie udało się utworzyć konta. Spróbuj ponownie."},409); }
    } else {
      const salt=random(16), pwh=await passwordHash(password,salt);
      await env.DB.prepare("UPDATE users SET password_salt=?,password_hash=?,active=1 WHERE id=? AND email_verified=0").bind(salt,pwh,userId).run();
    }
    await env.DB.prepare("DELETE FROM email_verifications WHERE user_id=? AND used_at IS NULL").bind(userId).run();
    const token=random(32), verificationId=random(16), expires=Math.floor(Date.now()/1000)+86400;
    await env.DB.prepare("INSERT INTO email_verifications (id,user_id,token_hash,expires_at) VALUES (?,?,?,?)").bind(verificationId,userId,await sha(token),expires).run();
    const link=new URL("/auth/verify",url.origin); link.searchParams.set("token",token);
    const sent=await sendVerificationEmail(env,email,link.toString());
    if(!sent) {
      await env.DB.prepare("DELETE FROM email_verifications WHERE id=?").bind(verificationId).run();
      if(!user) await env.DB.prepare("DELETE FROM users WHERE id=? AND email_verified=0").bind(userId).run();
      return json({error:"Nie udało się wysłać wiadomości. Sprawdź konfigurację nadawcy e-mail i spróbuj ponownie."},502);
    }
    return json({message:"Wysłaliśmy link potwierdzający na podany adres. Otwórz wiadomość i kliknij POTWIERDŹ E-MAIL. Link jest ważny 24 godziny."},202);
  }
  if(req.method==="GET" && path==="/auth/verify") {
    const token=url.searchParams.get("token")||"";
    if(token.length<20||token.length>200) return new Response("<h2>Link potwierdzający jest nieprawidłowy.</h2>",{status:400,headers:{"content-type":"text/html; charset=utf-8","cache-control":"no-store"}});
    const row=await env.DB.prepare("SELECT id,user_id,expires_at,used_at FROM email_verifications WHERE token_hash=?").bind(await sha(token)).first<any>();
    if(!row||row.used_at||Number(row.expires_at)<Date.now()/1000) return new Response("<!doctype html><html lang='pl'><meta charset='utf-8'><title>BTTS</title><body style='background:#090909;color:white;font-family:Arial;padding:30px'><h2 style='color:#e32636'>Link wygasł lub został już użyty</h2><p>Wróć do aplikacji BTTS i spróbuj zarejestrować się ponownie.</p></body></html>",{status:400,headers:{"content-type":"text/html; charset=utf-8","cache-control":"no-store"}});
    await env.DB.batch([
      env.DB.prepare("UPDATE users SET email_verified=1 WHERE id=? AND active=1").bind(row.user_id),
      env.DB.prepare("UPDATE email_verifications SET used_at=? WHERE id=? AND used_at IS NULL").bind(new Date().toISOString(),row.id)
    ]);
    return new Response("<!doctype html><html lang='pl'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>BTTS — potwierdzono e-mail</title><body style='background:#090909;color:white;font-family:Arial;padding:30px;text-align:center'><h1 style='color:#e32636'>BTTS</h1><h2>Adres e-mail potwierdzony!</h2><p>Konto jest aktywne. Wróć do aplikacji i zaloguj się swoim e-mailem oraz hasłem.</p></body></html>",{status:200,headers:{"content-type":"text/html; charset=utf-8","cache-control":"no-store"}});
  }
  if(req.method==="POST" && path==="/admin/invite") {
    const c=await auth(req,env); if(!c||c.role!=="admin") return json({error:"Brak uprawnień administratora."},403);
    const b=await body(req), email=String(b.email||"").trim().toLowerCase();
    if(!validEmail(email)||email===env.ADMIN_EMAIL.toLowerCase()) return json({error:"Nieprawidłowy adres e-mail."},400);
    const code=random(32), ttl=Number(env.INVITE_TTL_SECONDS||604800), id=random(16);
    await env.DB.prepare("INSERT INTO invites (id,email,token_hash,expires_at) VALUES (?,?,?,?)").bind(id,email,await sha(code),Math.floor(Date.now()/1000)+ttl).run();
    return json({email,invite_code:code,expires_in_seconds:ttl,delivery:"manual"},201);
  }
  if(req.method==="POST" && path==="/admin/revoke") {
    const c=await auth(req,env); if(!c||c.role!=="admin") return json({error:"Brak uprawnień administratora."},403);
    const b=await body(req), email=String(b.email||"").trim().toLowerCase();
    if(!validEmail(email)||email===env.ADMIN_EMAIL.toLowerCase()) return json({error:"Nie można zablokować tego konta."},400);
    const result=await env.DB.prepare("UPDATE users SET active=0 WHERE email=? COLLATE NOCASE").bind(email).run();
    return json({revoked:result.meta.changes>0});
  }
  if(req.method==="GET" && path==="/api/devices") {
    const c=await auth(req,env); if(!c) return json({error:"Zaloguj się ponownie."},401);
    const rows=await env.DB.prepare("SELECT device_id,device_name,first_seen_at,last_seen_at,last_country FROM user_devices WHERE user_id=? AND revoked_at IS NULL ORDER BY last_seen_at DESC").bind(c.sub).all<any>();
    const events=await env.DB.prepare("SELECT event_type,details,created_at FROM security_events WHERE user_id=? AND created_at>=strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 days') ORDER BY id DESC LIMIT 12").bind(c.sub).all<any>();
    return json({devices:(rows.results||[]).map((d:any)=>({...d,current:d.device_id===c.device_id})),alerts:events.results||[]});
  }
  if(req.method==="POST" && path==="/api/devices/revoke") {
    const c=await auth(req,env); if(!c) return json({error:"Zaloguj się ponownie."},401);
    const b=await body(req), deviceId=String(b.device_id||"");
    if(!deviceId || deviceId===c.device_id) return json({error:"Nie można usunąć urządzenia, na którym jesteś teraz zalogowany."},400);
    const result=await env.DB.prepare("UPDATE user_devices SET revoked_at=? WHERE user_id=? AND device_id=? AND revoked_at IS NULL").bind(new Date().toISOString(),c.sub,deviceId).run();
    if(!result.meta.changes) return json({error:"Nie znaleziono aktywnego urządzenia."},404);
    await env.DB.prepare("INSERT INTO security_events (user_id,event_type,details) VALUES (?,'device_revoked',?)").bind(c.sub,JSON.stringify({device_id:deviceId})).run();
    return json({ok:true});
  }
  if(req.method==="GET" && path==="/api/feed") {
    const c=await auth(req,env); if(!c) return json({error:"Zaloguj się ponownie."},401);
    const row=await env.DB.prepare("SELECT payload,updated_at FROM mobile_feed WHERE id=1").first<any>();
    if(!row) return json({error:"Feed jeszcze nie został opublikowany.",doubles:[],security_alerts:[]},200);
    try {
      const feed=JSON.parse(row.payload);
      const events=await env.DB.prepare("SELECT id,event_type,details,created_at FROM security_events WHERE user_id=? AND id>(SELECT COALESCE(MAX(id),0)-20 FROM security_events WHERE user_id=?) ORDER BY id ASC LIMIT 20").bind(c.sub,c.sub).all<any>();
      return json({...feed,security_alerts:events.results||[]});
    } catch { return json({error:"Nieprawidłowe dane feedu."},500); }
  }
  if(req.method==="GET" && path==="/api/chat/live") {
    const c=await auth(req,env); if(!c) return json({error:"Zaloguj się ponownie."},401);
    const id=env.CHAT_ROOM.idFromName("global");
    const target=new URL("https://chat-room/live");
    target.searchParams.set("user",c.sub);
    return env.CHAT_ROOM.get(id).fetch(new Request(target.toString(),req));
  }
  if(req.method==="GET" && path==="/api/chat") {
    const c=await auth(req,env); if(!c) return json({error:"Zaloguj się ponownie."},401);
    const rows=await env.DB.prepare("SELECT id,nickname,message,created_at FROM chat_messages WHERE deleted_at IS NULL ORDER BY id DESC LIMIT 80").all<any>();
    const active=await env.DB.prepare("SELECT COUNT(DISTINCT user_id) AS count FROM chat_messages WHERE created_at>=strftime('%Y-%m-%dT%H:%M:%fZ','now','-2 minutes') AND deleted_at IS NULL").first<any>();
    return json({messages:(rows.results||[]).reverse(),active_users:Number(active?.count||0)});
  }
  if(req.method==="POST" && path==="/api/chat") {
    const c=await auth(req,env); if(!c) return json({error:"Zaloguj się ponownie."},401);
    const b=await body(req);
    const nickname=String(b.nickname||"").replace(/[<>\u0000-\u001F]/g,"").trim().slice(0,24);
    const message=String(b.message||"").replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g,"").trim();
    if(nickname.length<2) return json({error:"Nick musi mieć od 2 do 24 znaków."},400);
    if(!message||message.length>500) return json({error:"Wiadomość musi mieć od 1 do 500 znaków."},400);
    const recent=await env.DB.prepare("SELECT created_at FROM chat_messages WHERE user_id=? ORDER BY id DESC LIMIT 1").bind(c.sub).first<any>();
    if(recent && Date.now()-Date.parse(recent.created_at)<3000) return json({error:"Odczekaj chwilę przed kolejną wiadomością."},429);
    const result=await env.DB.prepare("INSERT INTO chat_messages (user_id,nickname,message) VALUES (?,?,?)").bind(c.sub,nickname,message).run();
    const row=await env.DB.prepare("SELECT id,nickname,message,created_at FROM chat_messages WHERE id=?").bind(result.meta.last_row_id).first<any>();
    try {
      const room=env.CHAT_ROOM.get(env.CHAT_ROOM.idFromName("global"));
      await room.fetch("https://chat-room/broadcast",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({message:row})});
    } catch(error) {
      console.error("BTTS chat live broadcast failed; message remains saved in D1:",error);
    }
    return json({message:row},201);
  }
  if((req.method==="GET" || req.method==="PUT") && path==="/internal/state") {
    const supplied=req.headers.get("authorization")?.replace(/^Bearer\s+/i,"")||"";
    if(!env.FEED_PUBLISH_TOKEN||supplied!==env.FEED_PUBLISH_TOKEN) return json({error:"Unauthorized"},401);
    if(req.method==="GET") {
      const meta=await env.DB.prepare("SELECT updated_at,chunk_count FROM bot_state_meta WHERE id=1").first<any>();
      if(!meta) return json({found:false});
      const result=await env.DB.prepare("SELECT payload FROM bot_state_chunks ORDER BY seq").all<any>();
      if(!result.success || result.results.length!==meta.chunk_count) return json({error:"Niekompletny zapis stanu BTTS w D1."},500);
      const decoded=result.results.map((row:any)=>Uint8Array.from(atob(row.payload), (ch:string)=>ch.charCodeAt(0)));
      const total=decoded.reduce((sum: number, part:Uint8Array)=>sum+part.length,0);
      const bytes=new Uint8Array(total);
      let offset=0;
      for(const part of decoded){bytes.set(part,offset);offset+=part.length;}
      return new Response(new TextDecoder().decode(bytes),{status:200,headers:{"content-type":"application/json; charset=utf-8","cache-control":"no-store","x-state-updated-at":meta.updated_at}});
    }
    const raw=await req.text();
    const bytes=encoder.encode(raw);
    if(bytes.length>4500000) return json({error:"Stan bota przekracza limit 4,5 MB."},413);
    let parsed:any;
    try { parsed=JSON.parse(raw); } catch { return json({error:"Stan nie jest poprawnym JSON."},400); }
    if(!parsed || typeof parsed!=="object" || Array.isArray(parsed) || !Array.isArray(parsed.picks)) return json({error:"Nieprawidłowy format stanu bota."},400);
    const updated=new Date().toISOString();
    const chunkSize=48*1024;
    const statements:D1PreparedStatement[]=[env.DB.prepare("DELETE FROM bot_state_chunks")];
    let seq=0;
    for(let offset=0;offset<bytes.length;offset+=chunkSize){
      const chunk=bytes.subarray(offset,Math.min(offset+chunkSize,bytes.length));
      let binary="";
      for(let i=0;i<chunk.length;i++) binary+=String.fromCharCode(chunk[i]);
      const encoded=btoa(binary);
      statements.push(env.DB.prepare("INSERT INTO bot_state_chunks (seq,payload) VALUES (?,?)").bind(seq++,encoded));
    }
    statements.push(env.DB.prepare("INSERT INTO bot_state_meta (id,updated_at,chunk_count) VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at,chunk_count=excluded.chunk_count").bind(updated,seq));
    await env.DB.batch(statements);
    return json({ok:true,bytes:bytes.length,chunks:seq,updated_at:updated});
  }
  if(req.method==="POST" && path==="/internal/publish") {
    const supplied=req.headers.get("authorization")?.replace(/^Bearer\s+/i,"")||"";
    if(!env.FEED_PUBLISH_TOKEN||supplied!==env.FEED_PUBLISH_TOKEN) return json({error:"Unauthorized"},401);
    const b=await body(req), payload=(b.payload&&typeof b.payload==="object")?b.payload:b;
    const safe=JSON.stringify(payload);
    if(safe.length>900000) return json({error:"Feed jest zbyt duży."},413);
    await env.DB.prepare("INSERT INTO mobile_feed (id,payload,updated_at) VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at").bind(safe,new Date().toISOString()).run();
    return json({ok:true,bytes:safe.length});
  }
  return json({error:"Not found"},404);
}
export default { fetch(req:Request,env:Env) { return handle(req,env).catch((error)=>{ console.error("BTTS DUBLE Worker request failed:",error); return json({error:"Błąd serwera. Szczegóły zapisano w logach Cloudflare."},500); }); } };


export class ChatRoom {
  constructor(private state: DurableObjectState, private env: Env) {}

  private broadcast(data: unknown) {
    const payload=JSON.stringify(data);
    const sockets=this.state.getWebSockets();
    for(const socket of sockets) {
      try { socket.send(payload); } catch { /* a closing socket is ignored */ }
    }
  }

  async fetch(request: Request): Promise<Response> {
    const url=new URL(request.url);
    if(request.method==="POST" && url.pathname==="/broadcast") {
      const data=await request.json() as {message?:unknown};
      if(data.message) this.broadcast({type:"message",message:data.message});
      return new Response(null,{status:204});
    }
    if(request.method==="GET" && url.pathname==="/live") {
      if(request.headers.get("Upgrade")?.toLowerCase()!=="websocket") {
        return new Response("WebSocket upgrade required",{status:426});
      }
      if(!url.searchParams.get("user")) return new Response("Unauthorized",{status:401});
      const pair=new WebSocketPair();
      const client=pair[0], server=pair[1];
      this.state.acceptWebSocket(server);
      this.broadcast({type:"presence",active_users:this.state.getWebSockets().length});
      return new Response(null,{status:101,webSocket:client});
    }
    return new Response("Not found",{status:404});
  }

  webSocketClose(_socket: WebSocket) {
    this.broadcast({type:"presence",active_users:this.state.getWebSockets().length});
  }

  webSocketError(_socket: WebSocket) {
    this.broadcast({type:"presence",active_users:this.state.getWebSockets().length});
  }
}

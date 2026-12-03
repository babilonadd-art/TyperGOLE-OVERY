import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  if (req.method !== "POST") return new Response("Method not allowed", { status: 405, headers: cors });

  const url = Deno.env.get("SUPABASE_URL");
  const anonKey = Deno.env.get("SUPABASE_ANON_KEY");
  const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  const adminEmail = (Deno.env.get("ADMIN_EMAIL") ?? "").trim().toLowerCase();
  if (!url || !anonKey || !serviceKey || !adminEmail) {
    return new Response(JSON.stringify({ error: "Server is not configured" }), {
      status: 500, headers: { ...cors, "Content-Type": "application/json" },
    });
  }

  const authHeader = req.headers.get("Authorization") ?? "";
  const token = authHeader.replace(/^Bearer\s+/i, "");
  if (!token) return new Response(JSON.stringify({ error: "Authentication required" }), {
    status: 401, headers: { ...cors, "Content-Type": "application/json" },
  });

  const userClient = createClient(url, anonKey, { global: { headers: { Authorization: `Bearer ${token}` } } });
  const { data: { user }, error: userError } = await userClient.auth.getUser();
  if (userError || !user || (user.email ?? "").toLowerCase() !== adminEmail) {
    return new Response(JSON.stringify({ error: "Only the app administrator can invite users" }), {
      status: 403, headers: { ...cors, "Content-Type": "application/json" },
    });
  }

  let email = "";
  try {
    const body = await req.json();
    email = String(body.email ?? "").trim().toLowerCase();
  } catch {
    return new Response(JSON.stringify({ error: "Invalid request body" }), {
      status: 400, headers: { ...cors, "Content-Type": "application/json" },
    });
  }
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    return new Response(JSON.stringify({ error: "Enter a valid email address" }), {
      status: 400, headers: { ...cors, "Content-Type": "application/json" },
    });
  }

  const admin = createClient(url, serviceKey);
  const { error } = await admin.auth.admin.inviteUserByEmail(email, {
    redirectTo: "pl.bttsduble://login-callback/",
    data: { must_set_password: true },
  });
  if (error) return new Response(JSON.stringify({ error: error.message }), {
    status: 400, headers: { ...cors, "Content-Type": "application/json" },
  });

  return new Response(JSON.stringify({ invited: true }), {
    status: 200, headers: { ...cors, "Content-Type": "application/json" },
  });
});

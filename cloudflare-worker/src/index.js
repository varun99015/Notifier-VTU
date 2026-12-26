/**
 * Cloudflare Worker scheduled trigger for VTU Internship Alert Bot.
 * Fires reliably every 10 minutes and invokes GitHub Actions workflow_dispatch.
 */

async function triggerWorkflow(env) {
  const token = env.GITHUB_TOKEN;
  if (!token) {
    throw new Error("Missing GITHUB_TOKEN secret in Cloudflare Worker.");
  }

  const owner = env.GITHUB_OWNER || "varun99015";
  const repo = env.GITHUB_REPO || "Notifier-VTU";
  const workflow = env.GITHUB_WORKFLOW || "internship-monitor.yml";
  const ref = env.GITHUB_REF || "main";

  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "vtu-internship-cron-trigger/1.0",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref }),
  });

  if (!response.ok) {
    const errBody = await response.text();
    throw new Error(
      `GitHub workflow_dispatch failed with ${response.status}: ${errBody}`
    );
  }

  return { ok: true, status: response.status, ref, workflow };
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(
      triggerWorkflow(env).then((res) => {
        console.log("Triggered GitHub workflow:", JSON.stringify(res));
      })
    );
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") {
      return Response.json({ status: "ok", cron: "*/10 * * * *" });
    }
    return Response.json(
      {
        service: "vtu-internship-cron-trigger",
        message: "Scheduled cron runs every 10 minutes.",
      },
      { status: 200 }
    );
  },
};

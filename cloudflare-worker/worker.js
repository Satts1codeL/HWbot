/**
 * Cloudflare Worker scheduled trigger for GitHub Actions workflow_dispatch.
 * Runs reliably every 5 minutes without GitHub Actions' native cron queue lag.
 *
 * Required Worker Secret:
 *   GITHUB_TOKEN - Fine-grained GitHub PAT with Actions: Read and write on this repo.
 */
export default {
  async scheduled(event, env, ctx) {
    const owner = env.GITHUB_OWNER || "Satts1codeL";
    const repo = env.GITHUB_REPO || "HWbot";
    const workflow = env.GITHUB_WORKFLOW || "monitor.yml";
    const ref = env.GITHUB_REF || "master";

    if (!env.GITHUB_TOKEN) {
      throw new Error("Missing GITHUB_TOKEN secret in Cloudflare Worker.");
    }

    const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;
    const resp = await fetch(url, {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        "Content-Type": "application/json",
        "User-Agent": "hwbot-external-cron",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ ref }),
    });

    if (!resp.ok) {
      const body = await resp.text();
      throw new Error(`GitHub dispatch failed (${resp.status}): ${body}`);
    }
  },
};

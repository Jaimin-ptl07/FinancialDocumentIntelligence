// Phase 6 screenshots: Prompts & models, and the sign-in page.

const refused = (status, detail) => ({
  __raw: { status, contentType: "application/json", body: JSON.stringify({ detail }) },
});

export const shots = [
  { name: "prompts-editor", path: "/prompts?op=research.turn", viewport: { width: 1440, height: 1000 } },
  { name: "prompts-history", path: "/prompts?op=research.turn&tab=history", themes: ["light"] },
  {
    name: "prompts-non-admin",
    path: "/prompts",
    themes: ["light"],
    routes: [["GET", /^\/api\/v1\/admin\/llm-registry\/context$/, refused(403, "Admins only.")]],
  },
  { name: "login", path: "/login" },
  {
    name: "login-error",
    path: "/login?next=/companies",
    themes: ["light"],
    routes: [["POST", /^\/auth\/login$/, refused(401, "Invalid credentials.")]],
    act: async (page) => {
      await page.getByLabel("Email").fill("ananya.rao@example.com");
      await page.getByLabel("Password").fill("not-the-password");
      await page.getByRole("button", { name: "Sign in" }).click();
      await page.getByText("Invalid credentials.").waitFor();
    },
  },
];

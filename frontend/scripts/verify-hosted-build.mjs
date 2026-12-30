import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';

const frontend = fileURLToPath(new URL('../', import.meta.url));
const publicConfig = {
  VITE_API_URL: 'https://api.example.test',
  VITE_SUPABASE_URL: 'https://auth.example.test',
  VITE_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_echograph_ci_only',
};

for (const filename of ['.env', '.env.local', '.env.production', '.env.production.local']) {
  if (existsSync(join(frontend, filename))) {
    throw new Error(`Remove ${filename} from the hosted smoke-build checkout.`);
  }
}

execFileSync('npm', ['run', 'build'], {
  cwd: frontend,
  env: { PATH: process.env.PATH, CI: 'true', ...publicConfig },
  stdio: 'inherit',
});

const output = join(frontend, 'dist');
const contents = readdirSync(output, { recursive: true, withFileTypes: true })
  .filter(file => file.isFile())
  .map(file => readFileSync(join(file.parentPath, file.name), 'utf8'));

for (const [name, value] of Object.entries(publicConfig)) {
  if (!contents.some(content => content.includes(value))) {
    throw new Error(`Missing expected public configuration ${name}.`);
  }
}

function isServiceRoleJwt(token) {
  try {
    const payload = Buffer.from(token.split('.')[1], 'base64url');
    return JSON.parse(payload.toString()).role === 'service_role';
  } catch {
    return false;
  }
}

for (const content of contents) {
  const tokens = content.match(/eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g) ?? [];
  if (/sb_secret_[A-Za-z0-9_-]+|postgres(?:ql)?(?:\+psycopg)?:\/\//.test(content) ||
      tokens.some(isServiceRoleJwt)) {
    throw new Error('Found a server credential pattern in the frontend build.');
  }
}

import { defineConfig, loadEnv } from 'vite';
import { readConfig } from './src/api.ts';

export default defineConfig(({ mode }) => {
  // Reject accidental service-role credentials before creating a public bundle.
  // Unconfigured CI builds are allowed and show a configuration error at runtime.
  const env = loadEnv(mode, '.', 'VITE_');
  const config = {
    VITE_API_URL: env.VITE_API_URL,
    VITE_SUPABASE_URL: env.VITE_SUPABASE_URL,
    VITE_SUPABASE_PUBLISHABLE_KEY: env.VITE_SUPABASE_PUBLISHABLE_KEY,
  };
  if (Object.values(config).some(value => value !== undefined)) readConfig(config);
  return {};
});

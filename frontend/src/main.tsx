import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { makeClient, readConfig } from './api';
import './styles.css';

const root = createRoot(document.getElementById('root')!);
try {
  const client = makeClient(readConfig({
    VITE_API_URL: import.meta.env.VITE_API_URL,
    VITE_SUPABASE_URL: import.meta.env.VITE_SUPABASE_URL,
    VITE_SUPABASE_PUBLISHABLE_KEY: import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY,
  }));
  root.render(<StrictMode><App client={client} /></StrictMode>);
} catch {
  root.render(<main><section className="panel"><h1>EchoGraph</h1>
    <p role="alert">Service configuration is missing or invalid. Contact the administrator.</p>
  </section></main>);
}

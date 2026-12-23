import { Auth0Client } from "@auth0/nextjs-auth0/server";

export const isAuth0Configured = Boolean(
  process.env.AUTH0_DOMAIN?.trim() &&
    process.env.AUTH0_CLIENT_ID?.trim() &&
    process.env.AUTH0_CLIENT_SECRET?.trim() &&
    process.env.AUTH0_SECRET?.trim()
);

/**
 * Auth0 client is only initialized when Auth0 environment variables are configured
 * (e.g. on Vercel), leaving local Docker deployments completely unaffected.
 */
export const auth0 = isAuth0Configured ? new Auth0Client() : null;

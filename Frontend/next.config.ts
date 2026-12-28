import type {NextConfig} from 'next';

const nextConfig: NextConfig = {
  /* config options here */
  ...(process.env.VERCEL ? {} : { output: 'standalone' }),
  devIndicators: false,
  typescript: {
    ignoreBuildErrors: true,
  },
  eslint: {
    ignoreDuringBuilds: true,
  },
  images: {
    remotePatterns: [
      {
        protocol: 'https',
        hostname: 'placehold.co',
        port: '',
        pathname: '/**',
      },
      {
        protocol: 'https',
        hostname: 'images.unsplash.com',
        port: '',
        pathname: '/**',
      },
      {
        protocol: 'https',
        hostname: 'picsum.photos',
        port: '',
        pathname: '/**',
      },
    ],
  },
  experimental: {
    staleTimes: {
      dynamic: 30,
    },
    serverActions: {
      bodySizeLimit: '10mb',
      allowedOrigins: [
        'crmrwtc4-9002.inc1.devtunnels.ms',
        'localhost:9002',
        '*.vercel.app',
        ...(process.env.VERCEL_URL ? [process.env.VERCEL_URL] : []),
      ],
    },
  },
};

export default nextConfig;

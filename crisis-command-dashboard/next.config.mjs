/** @type {import('next').NextConfig} */
const nextConfig = {
  // Type errors fail the build (CI runs `tsc --noEmit` too).
  images: {
    unoptimized: true,
  },
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
}

export default nextConfig

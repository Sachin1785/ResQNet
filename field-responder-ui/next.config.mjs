/** @type {import('next').NextConfig} */
const nextConfig = {
  // Type errors fail the build (CI also runs `tsc --noEmit`).
  images: {
    unoptimized: true,
  },
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
}

export default nextConfig

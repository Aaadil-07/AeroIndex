/** @type {import('next').NextConfig} */
const path = require("node:path");

module.exports = {
  reactStrictMode: true,
  experimental: {
    outputFileTracingRoot: path.join(__dirname, ".."),
    outputFileTracingIncludes: {
      "/api/airports": ["../data/india-airport-codes.csv"],
    },
  },
};

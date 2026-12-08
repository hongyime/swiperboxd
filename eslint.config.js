import js from "@eslint/js";
import globals from "globals";

export default [
  { ignores: ["node_modules/**", ".venv/**", ".vercel/**", "coverage/**"] },
  js.configs.recommended,
  {
    files: ["src/web/**/*.js", "extension/**/*.js", "tests/*.test.js", "eslint.config.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.browser,
        ...globals.node,
        chrome: "readonly",
        importScripts: "readonly",
        normalizeApiBase: "readonly",
        stripTags: "readonly",
        decodeEntities: "readonly",
      },
    },
    rules: {
      "no-unused-vars": "warn",
      "no-empty": "off",
      "no-useless-escape": "off",
    },
  },
];

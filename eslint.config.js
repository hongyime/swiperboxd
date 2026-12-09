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
      },
    },
    rules: {
      "no-unused-vars": [
        "warn",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrorsIgnorePattern: "^_" },
      ],
      "no-empty": "off",
      "no-useless-escape": "off",
    },
  },
  {
    // Extension files are classic scripts loaded via importScripts; `/* exported */`
    // marks helpers consumed by the other scripts.
    files: ["extension/**/*.js"],
    languageOptions: { sourceType: "script" },
  },
  {
    files: ["extension/background.js", "extension/popup.js"],
    languageOptions: {
      globals: {
        normalizeApiBase: "readonly",
        stripTags: "readonly",
        decodeEntities: "readonly",
      },
    },
  },
];

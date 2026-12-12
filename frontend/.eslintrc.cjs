module.exports = {
  root: true,
  env: { browser: true, es2020: true },
  parser: '@typescript-eslint/parser',
  parserOptions: { ecmaVersion: 'latest', sourceType: 'module' },
  extends: ['eslint:recommended', 'plugin:@typescript-eslint/recommended', 'plugin:react-hooks/recommended'],
  ignorePatterns: ['dist/', 'test-results/', 'playwright-report/'],
  overrides: [
    { files: ['*.config.ts', '*.spec.ts', 'tests/**/*.ts'], env: { node: true } },
  ],
}

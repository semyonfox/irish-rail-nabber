const { existsSync } = require("node:fs");
const { join } = require("node:path");

const firebase = "./google-services.json";

// app.json holds the settings. a build without the firebase file has no alerts
module.exports = ({ config }) =>
  existsSync(join(__dirname, firebase))
    ? { ...config, android: { ...config.android, googleServicesFile: firebase } }
    : config;

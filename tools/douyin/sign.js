// 用法：node sign.js "<query>" "<user-agent>"  -> 输出 a_bogus 签名
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const code = fs.readFileSync(path.join(__dirname, "a_bogus.js"), "utf8");
const sandbox = {
  console: { log: function () {}, warn: function () {}, error: function () {} },
  navigator: { userAgent: process.argv[3] || "", platform: "Win32", language: "zh-CN" },
  document: { cookie: "" },
  location: { href: "https://www.douyin.com/" },
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
sandbox.top = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const query = process.argv[2] || "";
const ua = process.argv[3] || "";
const sign = sandbox.generate_a_bogus(query, ua);
process.stdout.write(typeof sign === "string" ? sign : String(sign));

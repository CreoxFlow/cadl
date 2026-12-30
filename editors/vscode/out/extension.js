"use strict";

const vscode = require("vscode");
const cp = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

class CadlLspClient {
    constructor(outputChannel) {
        this.output = outputChannel;
        this.proc = null;
        this.nextId = 1;
        this.pending = new Map();
        this.buffer = Buffer.alloc(0);
        this.diagnostics = vscode.languages.createDiagnosticCollection("cadl");
        this.ready = false;
    }

    _resolveCommand() {
        const cfg = vscode.workspace.getConfiguration("cadl");
        const configuredCompiler = (cfg.get("compilerPath") || "").trim();
        const configuredPython = (cfg.get("pythonPath") || "").trim();
        const pyBin = configuredPython || (process.platform === "win32" ? "python" : "python3");

        if (configuredCompiler && fs.existsSync(configuredCompiler)) {
            if (configuredCompiler.toLowerCase().endsWith(".py")) {
                return { cmd: pyBin, args: [configuredCompiler, "lsp"] };
            }
            return { cmd: configuredCompiler, args: ["lsp"] };
        }

        const home = os.homedir();
        const nativeCandidates = process.platform === "win32"
            ? [path.join(home, "cadl", "bin", "cadlc.exe")]
            : [path.join(home, ".local", "bin", "cadlc"), path.join(home, "cadl", "bin", "cadlc")];
        for (const cand of nativeCandidates) {
            if (fs.existsSync(cand)) {
                return { cmd: cand, args: ["lsp"] };
            }
        }

        const pyCandidates = [
            path.join(home, "cadl", "bin", "cadlc.py"),
            path.join(home, ".cadl", "bin", "cadlc.py"),
        ];
        for (const cand of pyCandidates) {
            if (fs.existsSync(cand)) {
                return { cmd: pyBin, args: [cand, "lsp"] };
            }
        }

        // Fallback to cadlc on PATH
        return { cmd: process.platform === "win32" ? "cadlc" : "cadlc", args: ["lsp"] };
    }

    async start() {
        this.stop();
        const { cmd, args } = this._resolveCommand();
        this.output.appendLine(`[cadl-lsp] Starting: ${cmd} ${args.join(" ")}`);
        try {
            this.proc = cp.spawn(cmd, args, {
                stdio: ["pipe", "pipe", "pipe"],
                shell: process.platform === "win32" && cmd.endsWith(".cmd"),
            });
        } catch (err) {
            this.output.appendLine(`[cadl-lsp] Failed to spawn: ${err.message}`);
            return false;
        }

        this.proc.stdout.on("data", (chunk) => this._onData(chunk));
        this.proc.stderr.on("data", (chunk) => {
            this.output.appendLine(`[cadl-lsp stderr] ${chunk.toString("utf8").trim()}`);
        });
        this.proc.on("exit", (code, sig) => {
            this.output.appendLine(`[cadl-lsp] Exited (code=${code}, signal=${sig})`);
            this.ready = false;
            for (const [, p] of this.pending) {
                p.resolve(null);
            }
            this.pending.clear();
        });

        const rootUri =
            vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0
                ? vscode.workspace.workspaceFolders[0].uri.toString()
                : null;
        const res = await this.sendRequest("initialize", {
            processId: process.pid,
            rootUri,
            capabilities: {},
        });
        if (res) {
            this.sendNotification("initialized", {});
            this.ready = true;
            this.output.appendLine(`[cadl-lsp] Connected to ${res.serverInfo ? res.serverInfo.name + " " + res.serverInfo.version : "cadlc-lsp"}`);
            for (const doc of vscode.workspace.textDocuments) {
                if (doc.languageId === "cadl") {
                    this.didOpen(doc);
                }
            }
            return true;
        }
        return false;
    }

    stop() {
        this.ready = false;
        if (this.proc) {
            try {
                this.sendNotification("exit", {});
            } catch (_) {}
            try {
                this.proc.kill();
            } catch (_) {}
            this.proc = null;
        }
        this.buffer = Buffer.alloc(0);
        for (const [, p] of this.pending) {
            p.resolve(null);
        }
        this.pending.clear();
    }

    dispose() {
        this.stop();
        this.diagnostics.dispose();
    }

    _writeMessage(obj) {
        if (!this.proc || !this.proc.stdin || this.proc.stdin.destroyed) return;
        const body = Buffer.from(JSON.stringify(obj), "utf8");
        const header = Buffer.from(`Content-Length: ${body.length}\r\n\r\n`, "ascii");
        this.proc.stdin.write(Buffer.concat([header, body]));
    }

    sendNotification(method, params) {
        this._writeMessage({ jsonrpc: "2.0", method, params });
    }

    sendRequest(method, params, timeoutMs = 4000) {
        return new Promise((resolve) => {
            if (!this.proc || !this.proc.stdin || this.proc.stdin.destroyed) {
                resolve(null);
                return;
            }
            const id = this.nextId++;
            const timer = setTimeout(() => {
                if (this.pending.has(id)) {
                    this.pending.delete(id);
                    resolve(null);
                }
            }, timeoutMs);
            this.pending.set(id, {
                resolve: (val) => {
                    clearTimeout(timer);
                    resolve(val);
                },
            });
            this._writeMessage({ jsonrpc: "2.0", id, method, params });
        });
    }

    _onData(chunk) {
        this.buffer = Buffer.concat([this.buffer, chunk]);
        while (true) {
            const sepIdx = this.buffer.indexOf("\r\n\r\n");
            if (sepIdx === -1) break;
            const headerStr = this.buffer.slice(0, sepIdx).toString("ascii");
            const match = /Content-Length:\s*(\d+)/i.exec(headerStr);
            if (!match) {
                this.buffer = this.buffer.slice(sepIdx + 4);
                continue;
            }
            const length = parseInt(match[1], 10);
            const total = sepIdx + 4 + length;
            if (this.buffer.length < total) break;
            const bodyStr = this.buffer.slice(sepIdx + 4, total).toString("utf8");
            this.buffer = this.buffer.slice(total);
            try {
                const msg = JSON.parse(bodyStr);
                this._handleMessage(msg);
            } catch (e) {
                this.output.appendLine(`[cadl-lsp] JSON parse error: ${e.message}`);
            }
        }
    }

    _handleMessage(msg) {
        if (Object.prototype.hasOwnProperty.call(msg, "id") && this.pending.has(msg.id)) {
            const entry = this.pending.get(msg.id);
            this.pending.delete(msg.id);
            entry.resolve(msg.result !== undefined ? msg.result : null);
            return;
        }
        if (msg.method === "textDocument/publishDiagnostics" && msg.params) {
            const uri = vscode.Uri.parse(msg.params.uri);
            const diags = (msg.params.diagnostics || []).map((d) => {
                const range = new vscode.Range(
                    new vscode.Position(d.range.start.line, d.range.start.character),
                    new vscode.Position(d.range.end.line, d.range.end.character)
                );
                const sev =
                    d.severity === 2
                        ? vscode.DiagnosticSeverity.Warning
                        : d.severity === 3
                        ? vscode.DiagnosticSeverity.Information
                        : vscode.DiagnosticSeverity.Error;
                const diag = new vscode.Diagnostic(range, d.message, sev);
                diag.source = d.source || "cadlc";
                return diag;
            });
            this.diagnostics.set(uri, diags);
        }
    }

    didOpen(doc) {
        if (!this.ready) return;
        this.sendNotification("textDocument/didOpen", {
            textDocument: {
                uri: doc.uri.toString(),
                languageId: "cadl",
                version: doc.version,
                text: doc.getText(),
            },
        });
    }

    didChange(doc) {
        if (!this.ready) return;
        this.sendNotification("textDocument/didChange", {
            textDocument: { uri: doc.uri.toString(), version: doc.version },
            contentChanges: [{ text: doc.getText() }],
        });
    }

    didSave(doc) {
        if (!this.ready) return;
        this.sendNotification("textDocument/didSave", {
            textDocument: { uri: doc.uri.toString() },
            text: doc.getText(),
        });
    }

    didClose(doc) {
        if (!this.ready) return;
        this.sendNotification("textDocument/didClose", {
            textDocument: { uri: doc.uri.toString() },
        });
    }
}

const COMPLETION_KIND_MAP = {
    2: vscode.CompletionItemKind.Method,
    3: vscode.CompletionItemKind.Function,
    5: vscode.CompletionItemKind.Field,
    8: vscode.CompletionItemKind.Interface,
    9: vscode.CompletionItemKind.Module,
    13: vscode.CompletionItemKind.Enum,
    14: vscode.CompletionItemKind.Keyword,
    20: vscode.CompletionItemKind.EnumMember,
    21: vscode.CompletionItemKind.Constant,
    22: vscode.CompletionItemKind.Struct,
    25: vscode.CompletionItemKind.TypeParameter,
};

const SYMBOL_KIND_MAP = {
    6: vscode.SymbolKind.Method,
    10: vscode.SymbolKind.Enum,
    11: vscode.SymbolKind.Interface,
    12: vscode.SymbolKind.Function,
    14: vscode.SymbolKind.Constant,
    23: vscode.SymbolKind.Struct,
    26: vscode.SymbolKind.TypeParameter,
};

function toDocumentSymbol(sym) {
    const r = new vscode.Range(sym.range.start.line, sym.range.start.character, sym.range.end.line, sym.range.end.character);
    const sr = new vscode.Range(
        sym.selectionRange.start.line,
        sym.selectionRange.start.character,
        sym.selectionRange.end.line,
        sym.selectionRange.end.character
    );
    const ds = new vscode.DocumentSymbol(sym.name, sym.detail || "", SYMBOL_KIND_MAP[sym.kind] || vscode.SymbolKind.Function, r, sr);
    if (Array.isArray(sym.children)) {
        ds.children = sym.children.map(toDocumentSymbol);
    }
    return ds;
}

let activeClient = null;

async function activate(context) {
    const output = vscode.window.createOutputChannel("CADL Language Server");
    context.subscriptions.push(output);

    const cfg = vscode.workspace.getConfiguration("cadl");
    if (!cfg.get("enableLsp", true)) {
        return;
    }

    const client = new CadlLspClient(output);
    activeClient = client;
    context.subscriptions.push(client);

    const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    statusBar.text = "$(circuit-board) CADL LSP";
    statusBar.tooltip = "CADL Language Server (click to restart)";
    statusBar.command = "cadl.restartServer";
    statusBar.show();
    context.subscriptions.push(statusBar);

    await client.start();

    let changeTimer = null;
    context.subscriptions.push(
        vscode.workspace.onDidOpenTextDocument((doc) => {
            if (doc.languageId === "cadl") client.didOpen(doc);
        }),
        vscode.workspace.onDidChangeTextDocument((ev) => {
            if (ev.document.languageId !== "cadl") return;
            if (changeTimer) clearTimeout(changeTimer);
            changeTimer = setTimeout(() => client.didChange(ev.document), 150);
        }),
        vscode.workspace.onDidSaveTextDocument((doc) => {
            if (doc.languageId === "cadl") client.didSave(doc);
        }),
        vscode.workspace.onDidCloseTextDocument((doc) => {
            if (doc.languageId === "cadl") client.didClose(doc);
        }),
        vscode.commands.registerCommand("cadl.restartServer", async () => {
            const ok = await client.start();
            vscode.window.showInformationMessage(ok ? "CADL Language Server restarted." : "Failed to start CADL Language Server. Check CADL output.");
        }),
        vscode.languages.registerHoverProvider("cadl", {
            async provideHover(doc, pos) {
                if (!client.ready) return null;
                const res = await client.sendRequest("textDocument/hover", {
                    textDocument: { uri: doc.uri.toString() },
                    position: { line: pos.line, character: pos.character },
                });
                if (!res || !res.contents) return null;
                const val = typeof res.contents === "string" ? res.contents : res.contents.value || "";
                if (!val) return null;
                const md = new vscode.MarkdownString(val);
                md.isTrusted = false;
                return new vscode.Hover(md);
            },
        }),
        vscode.languages.registerDefinitionProvider("cadl", {
            async provideDefinition(doc, pos) {
                if (!client.ready) return null;
                const res = await client.sendRequest("textDocument/definition", {
                    textDocument: { uri: doc.uri.toString() },
                    position: { line: pos.line, character: pos.character },
                });
                if (!res || !res.uri || !res.range) return null;
                return new vscode.Location(
                    vscode.Uri.parse(res.uri),
                    new vscode.Range(res.range.start.line, res.range.start.character, res.range.end.line, res.range.end.character)
                );
            },
        }),
        vscode.languages.registerCompletionItemProvider(
            "cadl",
            {
                async provideCompletionItems(doc, pos) {
                    if (!client.ready) return [];
                    const res = await client.sendRequest("textDocument/completion", {
                        textDocument: { uri: doc.uri.toString() },
                        position: { line: pos.line, character: pos.character },
                    });
                    if (!res || !Array.isArray(res.items)) return [];
                    return res.items.map((it) => {
                        const ci = new vscode.CompletionItem(it.label, COMPLETION_KIND_MAP[it.kind] || vscode.CompletionItemKind.Text);
                        if (it.detail) ci.detail = it.detail;
                        if (it.documentation) ci.documentation = new vscode.MarkdownString(String(it.documentation));
                        return ci;
                    });
                },
            },
            ".",
            ":"
        ),
        vscode.languages.registerDocumentSymbolProvider("cadl", {
            async provideDocumentSymbols(doc) {
                if (!client.ready) return [];
                const res = await client.sendRequest("textDocument/documentSymbol", {
                    textDocument: { uri: doc.uri.toString() },
                });
                if (!Array.isArray(res)) return [];
                return res.map(toDocumentSymbol);
            },
        }),
        vscode.languages.registerDocumentFormattingEditProvider("cadl", {
            async provideDocumentFormattingEdits(doc) {
                if (!client.ready) return [];
                const res = await client.sendRequest("textDocument/formatting", {
                    textDocument: { uri: doc.uri.toString() },
                    options: { tabSize: 4, insertSpaces: true },
                });
                if (!Array.isArray(res)) return [];
                return res.map((ed) =>
                    vscode.TextEdit.replace(
                        new vscode.Range(ed.range.start.line, ed.range.start.character, ed.range.end.line, ed.range.end.character),
                        ed.newText
                    )
                );
            },
        })
    );
}

function deactivate() {
    if (activeClient) {
        activeClient.stop();
        activeClient = null;
    }
}

module.exports = { activate, deactivate, CadlLspClient };

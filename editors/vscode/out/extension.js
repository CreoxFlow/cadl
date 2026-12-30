"use strict";

const vscode = require("vscode");
const cp = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

/**
 * Resolve how to invoke `cadlc` (prefers standalone native cadlc.exe/cadlc,
 * falls back to cadlc.py + Python, then `cadlc` on PATH).
 */
function resolveCadlcInvocation(subArgs = []) {
    const cfg = vscode.workspace.getConfiguration("cadl");
    const configuredCompiler = (cfg.get("compilerPath") || "").trim();
    const configuredPython = (cfg.get("pythonPath") || "").trim();
    const pyBin = configuredPython || (process.platform === "win32" ? "python" : "python3");

    if (configuredCompiler && fs.existsSync(configuredCompiler)) {
        if (configuredCompiler.toLowerCase().endsWith(".py")) {
            return { cmd: pyBin, args: [configuredCompiler, ...subArgs], isPython: true };
        }
        return { cmd: configuredCompiler, args: [...subArgs], isPython: false };
    }

    const home = os.homedir();
    const nativeCandidates = process.platform === "win32"
        ? [path.join(home, "cadl", "bin", "cadlc.exe")]
        : [path.join(home, ".local", "bin", "cadlc"), path.join(home, "cadl", "bin", "cadlc")];
    for (const cand of nativeCandidates) {
        if (fs.existsSync(cand)) {
            return { cmd: cand, args: [...subArgs], isPython: false };
        }
    }

    const pyCandidates = [
        path.join(home, "cadl", "bin", "cadlc.py"),
        path.join(home, ".cadl", "bin", "cadlc.py"),
    ];
    for (const cand of pyCandidates) {
        if (fs.existsSync(cand)) {
            return { cmd: pyBin, args: [cand, ...subArgs], isPython: true };
        }
    }

    return { cmd: "cadlc", args: [...subArgs], isPython: false };
}

function quoteShellArg(arg) {
    if (/^[A-Za-z0-9_./:\\-]+$/.test(arg)) return arg;
    return `"${String(arg).replace(/"/g, '\\"')}"`;
}

function formatTerminalCommand(cmd, args) {
    const quotedArgs = args.map(quoteShellArg).join(" ");
    if (process.platform === "win32") {
        const needsCallOp = /\s/.test(cmd) || /[\\/]/.test(cmd);
        const head = needsCallOp ? `& ${quoteShellArg(cmd)}` : cmd;
        return quotedArgs ? `${head} ${quotedArgs}` : head;
    }
    const head = quoteShellArg(cmd);
    return quotedArgs ? `${head} ${quotedArgs}` : head;
}

let cadlTerminal = null;
function getCadlTerminal(cwd) {
    if (cadlTerminal && cadlTerminal.exitStatus === undefined) {
        return cadlTerminal;
    }
    cadlTerminal = vscode.window.createTerminal({ name: "CADL", cwd });
    return cadlTerminal;
}

function runInCadlTerminal(subArgs, cwd, dedicatedName = null) {
    const { cmd, args } = resolveCadlcInvocation(subArgs);
    const term = dedicatedName
        ? vscode.window.createTerminal({ name: dedicatedName, cwd })
        : getCadlTerminal(cwd);
    term.show(true);
    if (!dedicatedName && cwd) {
        term.sendText(`cd ${quoteShellArg(cwd)}`, true);
    }
    term.sendText(formatTerminalCommand(cmd, args), true);
}

class CadlLspClient {
    constructor(outputChannel, onStatusChange) {
        this.output = outputChannel;
        this.onStatusChange = onStatusChange || (() => {});
        this.proc = null;
        this.nextId = 1;
        this.pending = new Map();
        this.buffer = Buffer.alloc(0);
        this.diagnostics = vscode.languages.createDiagnosticCollection("cadl");
        this.ready = false;
    }

    async start() {
        this.stop();
        const { cmd, args } = resolveCadlcInvocation(["lsp"]);
        this.output.appendLine(`[cadl-lsp] Starting: ${cmd} ${args.join(" ")}`);
        try {
            this.proc = cp.spawn(cmd, args, {
                stdio: ["pipe", "pipe", "pipe"],
                shell: process.platform === "win32" && cmd.endsWith(".cmd"),
            });
        } catch (err) {
            this.output.appendLine(`[cadl-lsp] Failed to spawn: ${err.message}`);
            this.onStatusChange(false);
            return false;
        }

        this.proc.stdout.on("data", (chunk) => this._onData(chunk));
        this.proc.stderr.on("data", (chunk) => {
            const text = chunk.toString("utf8").trim();
            if (text) this.output.appendLine(`[cadl-lsp stderr] ${text}`);
        });
        this.proc.on("exit", (code, sig) => {
            this.output.appendLine(`[cadl-lsp] Exited (code=${code}, signal=${sig})`);
            this.ready = false;
            this.onStatusChange(false);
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
            this.onStatusChange(true, res.serverInfo ? res.serverInfo.version : "");
            this.output.appendLine(
                `[cadl-lsp] Connected to ${res.serverInfo ? res.serverInfo.name + " " + res.serverInfo.version : "cadlc-lsp"}`
            );
            for (const doc of vscode.workspace.textDocuments) {
                if (doc.languageId === "cadl") {
                    this.didOpen(doc);
                }
            }
            return true;
        }
        this.onStatusChange(false);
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

/** Built-in signature help catalog for CADL v10 core, 3D, raycast, UI, and hot-reload APIs. */
const CADL_SIGNATURES = {
    println: { sig: "println(msg: str) -> void", doc: "Print a line to stdout.", params: ["msg: str"] },
    assert: { sig: "assert(cond: bool, msg: str) -> void", doc: "Abort with file:line diagnostic if cond is false.", params: ["cond: bool", "msg: str"] },
    hot_open: { sig: "hot_open(lib_path: str) -> ptr", doc: "Open a reloadable shared library (.dll/.so/.dylib) via shadow copy.", params: ["lib_path: str"] },
    hot_reload: { sig: "hot_reload(lib: ptr) -> bool", doc: "Check mtime/size and hot-swap the shared library if updated.", params: ["lib: ptr"] },
    hot_version: { sig: "hot_version(lib: ptr) -> i32", doc: "Return the current reload generation counter (1, 2, ...).", params: ["lib: ptr"] },
    hot_state_alloc: { sig: "hot_state_alloc(slots: i32) -> ptr", doc: "Allocate persistent state slots preserved across hot-reloads.", params: ["slots: i32"] },
    hot_call_state: { sig: "hot_call_state(lib: ptr, fn_name: str, state: ptr, dt: f32) -> i32", doc: "Invoke an exported tick/update function in the hot-reloaded module.", params: ["lib: ptr", "fn_name: str", "state: ptr", "dt: f32"] },
    ray_from_screen: { sig: "ray_from_screen(mx: f32, my: f32) -> void", doc: "Unproject screen pixel coordinates into the active 3D pick ray.", params: ["mx: f32", "my: f32"] },
    ray_set: { sig: "ray_set(ox: f32, oy: f32, oz: f32, dx: f32, dy: f32, dz: f32) -> void", doc: "Set an explicit world-space 3D ray origin and direction.", params: ["ox: f32", "oy: f32", "oz: f32", "dx: f32", "dy: f32", "dz: f32"] },
    ray_hit_sphere: { sig: "ray_hit_sphere(cx: f32, cy: f32, cz: f32, radius: f32) -> f32", doc: "Intersect active ray with sphere; returns hit distance >= 0 or -1.", params: ["cx: f32", "cy: f32", "cz: f32", "radius: f32"] },
    ray_hit_aabb: { sig: "ray_hit_aabb(minx: f32, miny: f32, minz: f32, maxx: f32, maxy: f32, maxz: f32) -> f32", doc: "Intersect active ray with axis-aligned bounding box; returns distance or -1.", params: ["minx: f32", "miny: f32", "minz: f32", "maxx: f32", "maxy: f32", "maxz: f32"] },
    ray_hit_terrain: { sig: "ray_hit_terrain(max_dist: f32) -> f32", doc: "Ray-march active ray against the 3D heightfield terrain.", params: ["max_dist: f32"] },
    ui_panel: { sig: "ui_panel(x: i32, y: i32, w: i32, h: i32, title: str) -> void", doc: "Draw an immediate-mode UI panel container.", params: ["x: i32", "y: i32", "w: i32", "h: i32", "title: str"] },
    ui_label: { sig: "ui_label(x: i32, y: i32, text: str) -> void", doc: "Draw a text label in the immediate-mode UI overlay.", params: ["x: i32", "y: i32", "text: str"] },
    ui_button: { sig: "ui_button(x: i32, y: i32, w: i32, h: i32, label: str) -> bool", doc: "Draw a clickable button; returns true on click.", params: ["x: i32", "y: i32", "w: i32", "h: i32", "label: str"] },
    ui_slider: { sig: "ui_slider(x: i32, y: i32, w: i32, label: str, val: f32, min_v: f32, max_v: f32) -> f32", doc: "Draw a draggable float slider; returns updated value.", params: ["x: i32", "y: i32", "w: i32", "label: str", "val: f32", "min_v: f32", "max_v: f32"] },
    ui_checkbox: { sig: "ui_checkbox(x: i32, y: i32, label: str, checked: bool) -> bool", doc: "Draw a toggleable checkbox; returns updated boolean.", params: ["x: i32", "y: i32", "label: str", "checked: bool"] },
    mesh_load_gltf: { sig: "mesh_load_gltf(path: str) -> i32", doc: "Load a static or skinned skeletal glTF 2.0 / GLB model and return its mesh handle.", params: ["path: str"] },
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

async function getActiveCadlFile(uriArg) {
    let targetUri = uriArg instanceof vscode.Uri ? uriArg : null;
    const editor = vscode.window.activeTextEditor;
    if (!targetUri && editor && editor.document.languageId === "cadl") {
        targetUri = editor.document.uri;
    }
    if (!targetUri) {
        vscode.window.showWarningMessage("Open a .cadl file first.");
        return null;
    }
    const cfg = vscode.workspace.getConfiguration("cadl");
    if (cfg.get("saveBeforeRun", true)) {
        const doc = vscode.workspace.textDocuments.find((d) => d.uri.toString() === targetUri.toString());
        if (doc && doc.isDirty) {
            await doc.save();
        }
    }
    return targetUri.fsPath;
}

async function createNewProjectWizard() {
    const choice = await vscode.window.showQuickPick(
        [
            { label: "$(terminal) CLI / General Project", description: "cadlc init <name>", kindKey: "init" },
            { label: "$(game) 2D Arcade Game Project", description: "cadlc new <name>", kindKey: "new" },
            { label: "$(cube) 3D Interactive Starter (UI + Raycast)", description: "Creates a v10 3D starter file", kindKey: "3d" },
        ],
        { placeHolder: "Select a CADL project template" }
    );
    if (!choice) return;

    const projName = await vscode.window.showInputBox({
        prompt: "Project name",
        placeHolder: "my_cadl_app",
        validateInput: (v) => (/^[A-Za-z0-9_-]+$/.test(v.trim()) ? null : "Use letters, numbers, underscores, or hyphens."),
    });
    if (!projName) return;

    const defaultParent =
        vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0
            ? vscode.workspace.workspaceFolders[0].uri
            : vscode.Uri.file(os.homedir());
    const picked = await vscode.window.showOpenDialog({
        canSelectFolders: true,
        canSelectFiles: false,
        canSelectMany: false,
        defaultUri: defaultParent,
        openLabel: "Create project here",
    });
    if (!picked || picked.length === 0) return;

    const parentDir = picked[0].fsPath;
    const projDir = path.join(parentDir, projName.trim());

    if (choice.kindKey === "3d") {
        fs.mkdirSync(projDir, { recursive: true });
        const mainPath = path.join(projDir, "main.cadl");
        fs.writeFileSync(
            mainPath,
            `// ${projName.trim()} — CADL v10 3D Starter\nfn main() {\n    println("CADL 3D Starter ready! Run with Ctrl+Alt+R or the Play button.");\n}\n`,
            "utf8"
        );
        const doc = await vscode.workspace.openTextDocument(mainPath);
        await vscode.window.showTextDocument(doc);
        vscode.window.showInformationMessage(`Created CADL 3D project at ${projDir}`);
        return;
    }

    const { cmd, args } = resolveCadlcInvocation([choice.kindKey, projName.trim()]);
    cp.execFile(cmd, args, { cwd: parentDir }, async (err, stdout, stderr) => {
        if (err) {
            vscode.window.showErrorMessage(`CADL project creation failed: ${stderr || err.message}`);
            return;
        }
        const mainCandidates = [path.join(projDir, "src", "main.cadl"), path.join(projDir, "main.cadl")];
        const openTarget = mainCandidates.find((p) => fs.existsSync(p));
        if (openTarget) {
            const doc = await vscode.workspace.openTextDocument(openTarget);
            await vscode.window.showTextDocument(doc);
        }
        vscode.window.showInformationMessage(`Created CADL project "${projName.trim()}"!`);
    });
}

let activeClient = null;

async function activate(context) {
    const output = vscode.window.createOutputChannel("CADL Language Server");
    context.subscriptions.push(output);

    // Status bar items
    const runStatus = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
    runStatus.text = "$(play) Run CADL";
    runStatus.tooltip = "Run active .cadl file (Ctrl+Alt+R)";
    runStatus.command = "cadl.runFile";
    context.subscriptions.push(runStatus);

    const watchStatus = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 99);
    watchStatus.text = "$(flame) Hot Watch";
    watchStatus.tooltip = "Start CADL Hot-Reload Watch (--hot) (Ctrl+Alt+H)";
    watchStatus.command = "cadl.watchHot";
    context.subscriptions.push(watchStatus);

    const lspStatus = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    lspStatus.text = "$(circuit-board) CADL LSP";
    lspStatus.tooltip = "CADL Language Server (click to restart)";
    lspStatus.command = "cadl.restartServer";
    lspStatus.show();
    context.subscriptions.push(lspStatus);

    function updateEditorStatusBars(editor) {
        const isCadl = Boolean(editor && editor.document && editor.document.languageId === "cadl");
        if (isCadl) {
            runStatus.show();
            watchStatus.show();
        } else {
            runStatus.hide();
            watchStatus.hide();
        }
    }
    updateEditorStatusBars(vscode.window.activeTextEditor);
    context.subscriptions.push(vscode.window.onDidChangeActiveTextEditor(updateEditorStatusBars));

    // Register one-click IDE commands (available even if LSP is disabled)
    context.subscriptions.push(
        vscode.commands.registerCommand("cadl.runFile", async (uri) => {
            const filePath = await getActiveCadlFile(uri);
            if (!filePath) return;
            runInCadlTerminal(["run", filePath], path.dirname(filePath));
        }),
        vscode.commands.registerCommand("cadl.runFileDebug", async (uri) => {
            const filePath = await getActiveCadlFile(uri);
            if (!filePath) return;
            runInCadlTerminal(["run", filePath, "--debug"], path.dirname(filePath));
        }),
        vscode.commands.registerCommand("cadl.buildFile", async (uri) => {
            const filePath = await getActiveCadlFile(uri);
            if (!filePath) return;
            runInCadlTerminal(["build", filePath], path.dirname(filePath));
        }),
        vscode.commands.registerCommand("cadl.buildShared", async (uri) => {
            const filePath = await getActiveCadlFile(uri);
            if (!filePath) return;
            runInCadlTerminal(["build", filePath, "--shared"], path.dirname(filePath));
        }),
        vscode.commands.registerCommand("cadl.watchHot", async (uri) => {
            const filePath = await getActiveCadlFile(uri);
            if (!filePath) return;
            const dir = path.dirname(filePath);
            const base = path.basename(filePath);
            const hostCandidates = fs
                .readdirSync(dir)
                .filter((f) => f.endsWith(".cadl") && f !== base && /host/i.test(f));
            let watchArgs = ["watch", filePath, "--hot"];
            if (hostCandidates.length > 0) {
                const pick = await vscode.window.showQuickPick(
                    [
                        ...hostCandidates.map((h) => ({ label: `$(rocket) With host: ${h}`, hostFile: path.join(dir, h) })),
                        { label: "$(flame) Shared library only (no host)", hostFile: null },
                    ],
                    { placeHolder: "Select hot-reload mode" }
                );
                if (!pick) return;
                if (pick.hostFile) {
                    watchArgs.push("--host", pick.hostFile);
                }
            }
            runInCadlTerminal(watchArgs, dir, `CADL Hot Watch (${base})`);
        }),
        vscode.commands.registerCommand("cadl.runTests", async () => {
            const editor = vscode.window.activeTextEditor;
            const cwd =
                editor && editor.document.languageId === "cadl"
                    ? path.dirname(editor.document.uri.fsPath)
                    : vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0
                    ? vscode.workspace.workspaceFolders[0].uri.fsPath
                    : os.homedir();
            runInCadlTerminal(["test"], cwd);
        }),
        vscode.commands.registerCommand("cadl.doctor", () => {
            const cwd =
                vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0
                    ? vscode.workspace.workspaceFolders[0].uri.fsPath
                    : os.homedir();
            runInCadlTerminal(["doctor"], cwd);
        }),
        vscode.commands.registerCommand("cadl.newProject", createNewProjectWizard)
    );

    // Inline CodeLens above fn main() and fn test_*()
    context.subscriptions.push(
        vscode.languages.registerCodeLensProvider("cadl", {
            provideCodeLenses(doc) {
                if (!vscode.workspace.getConfiguration("cadl").get("enableCodeLens", true)) return [];
                const lenses = [];
                for (let i = 0; i < doc.lineCount; i++) {
                    const line = doc.lineAt(i).text;
                    if (/^\s*(pub\s+)?fn\s+main\s*\(/.test(line)) {
                        const range = new vscode.Range(i, 0, i, 0);
                        lenses.push(
                            new vscode.CodeLens(range, { title: "▶ Run", command: "cadl.runFile", arguments: [doc.uri] }),
                            new vscode.CodeLens(range, { title: "⚙ Build", command: "cadl.buildFile", arguments: [doc.uri] }),
                            new vscode.CodeLens(range, { title: "🔥 Hot Watch", command: "cadl.watchHot", arguments: [doc.uri] })
                        );
                    } else if (/^\s*(pub\s+)?fn\s+test_[A-Za-z0-9_]*\s*\(/.test(line)) {
                        const range = new vscode.Range(i, 0, i, 0);
                        lenses.push(
                            new vscode.CodeLens(range, { title: "▶ Run Tests", command: "cadl.runTests" })
                        );
                    }
                }
                return lenses;
            },
        })
    );

    // Signature Help for CADL builtins
    context.subscriptions.push(
        vscode.languages.registerSignatureHelpProvider(
            "cadl",
            {
                provideSignatureHelp(doc, pos) {
                    const linePrefix = doc.lineAt(pos.line).text.slice(0, pos.character);
                    const m = /([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)$/.exec(linePrefix);
                    if (!m) return null;
                    const fnName = m[1];
                    const info = CADL_SIGNATURES[fnName];
                    if (!info) return null;
                    const activeParam = m[2].trim() === "" ? 0 : m[2].split(",").length - 1;
                    const sigInfo = new vscode.SignatureInformation(info.sig, new vscode.MarkdownString(info.doc));
                    sigInfo.parameters = info.params.map((p) => new vscode.ParameterInformation(p));
                    const help = new vscode.SignatureHelp();
                    help.signatures = [sigInfo];
                    help.activeSignature = 0;
                    help.activeParameter = Math.min(activeParam, Math.max(0, info.params.length - 1));
                    return help;
                },
            },
            "(",
            ","
        )
    );

    // Start LSP client
    const cfg = vscode.workspace.getConfiguration("cadl");
    if (!cfg.get("enableLsp", true)) {
        lspStatus.text = "$(circle-slash) CADL LSP (off)";
        return;
    }

    const client = new CadlLspClient(output, (ok, ver) => {
        lspStatus.text = ok
            ? `$(check) CADL LSP${ver ? " " + ver : ""}`
            : "$(warning) CADL LSP";
    });
    activeClient = client;
    context.subscriptions.push(client);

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
            vscode.window.showInformationMessage(
                ok ? "CADL Language Server restarted." : "Failed to start CADL Language Server. Check CADL output."
            );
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
                return res.map((ed) => {
                    const r = new vscode.Range(ed.range.start.line, ed.range.start.character, ed.range.end.line, ed.range.end.character);
                    return vscode.TextEdit.replace(r, ed.newText);
                });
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

module.exports = { activate, deactivate };

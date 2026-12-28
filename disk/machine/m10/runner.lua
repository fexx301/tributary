-- Fixed pre-fork M10 self-test runner (lives outside /srv/app and /etc/tributary).
-- Receives ZERO expected outputs, code, file contents, or workload scripts from argv.

local function read_text(path)
    local f = io.open(path, "rb")
    if not f then return nil end
    local d = f:read("a")
    f:close()
    return d
end

local function write_text(path, data)
    local f = assert(io.open(path, "wb"))
    assert(f:write(data))
    assert(f:close())
end

local function trim(s)
    if not s then return "" end
    return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

-- Minimal deterministic JSON serializer
local function json_escape(s)
    local map = { ['"'] = '\\"', ['\\'] = '\\\\', ['\b'] = '\\b', ['\f'] = '\\f', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t' }
    return '"' .. s:gsub('[%z\1-\31\\"]', function(c)
        return map[c] or string.format("\\u%04x", c:byte())
    end) .. '"'
end

local function is_array(t)
    local max_i, cnt = 0, 0
    for k, _ in pairs(t) do
        if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then return false end
        if k > max_i then max_i = k end
        cnt = cnt + 1
    end
    return cnt == max_i and cnt > 0
end

local function to_json(v, indent)
    indent = indent or 0
    local tv = type(v)
    if v == nil then return "null" end
    if tv == "boolean" then return v and "true" or "false" end
    if tv == "number" then
        if math.type(v) == "integer" then return tostring(v) end
        return string.format("%.6g", v)
    end
    if tv == "string" then return json_escape(v) end
    if tv == "table" then
        if v.__empty_array then return "[]" end
        local pad = string.rep(" ", indent + 2)
        local endpad = string.rep(" ", indent)
        if is_array(v) then
            local parts = {}
            for i = 1, #v do parts[i] = pad .. to_json(v[i], indent + 2) end
            return "[\n" .. table.concat(parts, ",\n") .. "\n" .. endpad .. "]"
        else
            local keys = {}
            for k, _ in pairs(v) do keys[#keys + 1] = k end
            table.sort(keys)
            if #keys == 0 then return "{}" end
            local parts = {}
            for _, k in ipairs(keys) do
                parts[#parts + 1] = pad .. json_escape(tostring(k)) .. ": " .. to_json(v[k], indent + 2)
            end
            return "{\n" .. table.concat(parts, ",\n") .. "\n" .. endpad .. "}"
        end
    end
    error("unsupported json type: " .. tv)
end

-- Parse /proc/self/mountinfo
local function parse_mountinfo(text)
    local out = {}
    if not text then return out end
    for line in text:gmatch("[^\n]+") do
        local left, right = line:match("^(.-) %- (.+)$")
        if left and right then
            local lp = {}
            for tok in left:gmatch("%S+") do lp[#lp + 1] = tok end
            local rp = {}
            for tok in right:gmatch("%S+") do rp[#rp + 1] = tok end
            if #lp >= 6 and #rp >= 3 then
                out[#out + 1] = {
                    dev = lp[3],
                    root = lp[4],
                    mount_point = lp[5],
                    mount_opts = lp[6],
                    fstype = rp[1],
                    source = rp[2],
                }
            end
        end
    end
    return out
end

local function resolve_mount(mounts, target)
    local best = nil
    local best_len = -1
    for _, m in ipairs(mounts) do
        local mp = m.mount_point
        local match = (mp == "/") or (target == mp) or (target:sub(1, #mp + 1) == mp .. "/")
        if match and #mp > best_len then
            best = m
            best_len = #mp
        end
    end
    return best
end

-- Walk a declared directory tree and hash every file
local function walk_tree(base_path, prefix, acc)
    local st = m10_host.stat_path(base_path)
    if not st then return end
    acc[prefix] = {
        kind = st.kind,
        mode = st.mode,
        uid = st.uid,
        gid = st.gid,
        dev = st.dev_major .. ":" .. st.dev_minor,
    }
    if st.kind == "file" then
        acc[prefix].size = st.size
        acc[prefix].sha256 = assert(m10_host.sha256_file(base_path))
        return
    end
    if st.kind == "dir" then
        local names = m10_host.list_dir(base_path) or {}
        table.sort(names)
        for _, name in ipairs(names) do
            walk_tree(base_path .. "/" .. name, prefix .. "/" .. name, acc)
        end
    end
end

-- Enumerate visible block devices in /sys/block (and record all raw entries transparently)
local function collect_block_devices()
    local vis, raw_all = {}, {}
    local names = m10_host.list_dir("/sys/block")
    if not names then return { __empty_array = true }, { __empty_array = true } end
    table.sort(names)
    for _, name in ipairs(names) do
        local dev_mm = trim(read_text("/sys/block/" .. name .. "/dev"))
        local sz_str = trim(read_text("/sys/block/" .. name .. "/size"))
        local sectors = tonumber(sz_str) or 0
        local entry = {
            name = name,
            dev = dev_mm,
            sectors = sectors,
            bytes = sectors * 512,
        }
        raw_all[#raw_all + 1] = entry
        if name:match("^vd") or name:match("^sd") or name:match("^nvme") or name:match("^hd") or name:match("^xvd")
           or (name:match("^loop") and sectors > 0) then
            vis[#vis + 1] = entry
        end
    end
    return (#vis == 0 and { __empty_array = true } or vis), (#raw_all == 0 and { __empty_array = true } or raw_all)
end

-- Parse key=value config file cleanly
local function parse_kv(text)
    local kv = {}
    for line in (text or ""):gmatch("[^\r\n]+") do
        local t = trim(line)
        if t ~= "" and t:sub(1, 1) ~= "#" then
            local k, v = t:match("^([%w_%-]+)%s*=%s*(.+)$")
            if k then kv[k] = trim(v) end
        end
    end
    return kv
end

-- Compile a Lua file to /tmp/*.luac and load back the compiled bytecode
local function compile_and_load(src_path, name)
    local chunk, err = loadfile(src_path, "t")
    if not chunk then error("compile failed (" .. src_path .. "): " .. tostring(err)) end
    local bc_path = "/tmp/" .. name .. ".luac"
    write_text(bc_path, string.dump(chunk, true))
    local loaded, err2 = loadfile(bc_path, "b")
    if not loaded then error("bytecode reload failed (" .. bc_path .. "): " .. tostring(err2)) end
    return loaded()
end

-- Run the combined application strictly from /srv/app and /etc/tributary
local function run_app()
    local manifest_fn = compile_and_load("/srv/app/manifest.lua", "manifest")
    local app_meta = manifest_fn
    if type(app_meta) == "function" then app_meta = app_meta() end
    assert(type(app_meta) == "table" and type(app_meta.module) == "string", "invalid /srv/app/manifest.lua")
    local mod_name = app_meta.module
    assert(mod_name:match("^[%w_%-]+$"), "invalid module name: " .. mod_name)

    local fn = compile_and_load("/srv/app/" .. mod_name .. ".lua", mod_name)
    assert(type(fn) == "function", "module did not return function: " .. mod_name)

    local entry_cfg_raw = assert(read_text("/etc/tributary/factor.conf"), "missing /etc/tributary/factor.conf")
    local entry_kv = parse_kv(entry_cfg_raw)
    local cfg_file = "factor.conf"
    local active_kv = entry_kv
    if entry_kv.config_ref then
        assert(entry_kv.config_ref:match("^[%w_%-%.]+$"), "invalid config_ref")
        cfg_file = entry_kv.config_ref
        local ref_raw = assert(read_text("/etc/tributary/" .. cfg_file), "missing referenced config: " .. cfg_file)
        active_kv = parse_kv(ref_raw)
    end

    local input_val = assert(tonumber(active_kv.input), "missing numeric input in config")
    local factor_val = assert(tonumber(active_kv.factor), "missing numeric factor in config")
    local computed = fn(input_val, factor_val)
    assert(type(computed) == "number", "computed result must be number")

    local obs_st = m10_host.stat_path("/srv/app/obsolete.txt")
    return {
        module = mod_name,
        config_file = cfg_file,
        label = active_kv.label or "",
        input = input_val,
        factor = factor_val,
        result = computed,
        obsolete_absent = (obs_st == nil),
    }
end

-- Collect full boot telemetry BEFORE and AFTER running the application
local u = m10_host.uname()
local mountinfo_raw = read_text("/proc/self/mountinfo") or ""
local mounts = parse_mountinfo(mountinfo_raw)
local st_root = m10_host.stat_path("/") or {}
local st_srv = m10_host.stat_path("/srv/app") or {}
local st_etc = m10_host.stat_path("/etc/tributary") or {}

local m_root = resolve_mount(mounts, "/") or {}
local m_srv = resolve_mount(mounts, "/srv/app") or {}
local m_etc = resolve_mount(mounts, "/etc/tributary") or {}

local payload = {}
walk_tree("/srv/app", "srv/app", payload)
walk_tree("/etc/tributary", "etc/tributary", payload)

local prov_raw = read_text("/etc/m10-provenance.json") or ""
local prov_sha = m10_host.sha256_file("/etc/m10-provenance.json") or ""
local run_id = prov_raw:match('"run_id"%s*:%s*"([^"]+)"') or ""
local run_nonce = prov_raw:match('"run_nonce"%s*:%s*"([^"]+)"') or ""
local case_id = prov_raw:match('"case_id"%s*:%s*"([^"]+)"') or ""
local v2_root_sha = prov_raw:match('"v2_root_sha256"%s*:%s*"([^"]+)"') or ""
local tmpl_sha = prov_raw:match('"runtime_template_sha256"%s*:%s*"([^"]+)"') or ""
local fs_uuid = prov_raw:match('"fs_uuid"%s*:%s*"([^"]+)"') or ""

local ok, app_or_err = pcall(run_app)
local exit_code = ok and 0 or 3

local vis_blocks, all_blocks = collect_block_devices()
local platform_mounts = {}
for _, m in ipairs(mounts) do
    if m.mount_point ~= "/" then
        platform_mounts[#platform_mounts + 1] = m
    end
end
if #platform_mounts == 0 then platform_mounts = { __empty_array = true } end

local record = {
    schema = "m10-boot-record-v1",
    pid = m10_host.getpid(),
    ppid = m10_host.getppid(),
    pid1_comm = trim(read_text("/proc/1/comm")),
    proc_cmdline = trim(read_text("/proc/cmdline")),
    run_id = run_id,
    run_nonce = run_nonce,
    case_id = case_id,
    v2_root_sha256 = v2_root_sha,
    runtime_template_sha256 = tmpl_sha,
    fs_uuid = fs_uuid,
    provenance_sha256 = prov_sha,
    runner_sha256 = m10_host.sha256_file("/opt/m10/runner.lua") or "",
    box_sha256 = m10_host.sha256_file("/box") or "",
    kernel_release = u.release or "",
    machine_arch = u.machine or "",
    boot_id = trim(read_text("/proc/sys/kernel/random/boot_id")),
    root_dev = (st_root.dev_major or -1) .. ":" .. (st_root.dev_minor or -1),
    srv_app_dev = (st_srv.dev_major or -1) .. ":" .. (st_srv.dev_minor or -1),
    etc_tributary_dev = (st_etc.dev_major or -1) .. ":" .. (st_etc.dev_minor or -1),
    root_mount = m_root,
    srv_app_mount = m_srv,
    etc_tributary_mount = m_etc,
    platform_mounts = platform_mounts,
    root_mountinfo = mountinfo_raw,
    visible_block_devices = vis_blocks,
    all_block_devices = all_blocks,
    observed_payload = payload,
    app_ok = ok,
    exit_status = exit_code,
    app_result = ok and app_or_err or nil,
    app_error = (not ok) and tostring(app_or_err) or "",
}

local serialized = to_json(record, 0)
pcall(write_text, "/tmp/m10-boot-record.json", serialized .. "\n")
io.write("M10_BOOT_RECORD_BEGIN\n")
io.write(serialized .. "\n")
io.write("M10_BOOT_RECORD_END\n")
io.flush()
m10_host.sync()
return exit_code

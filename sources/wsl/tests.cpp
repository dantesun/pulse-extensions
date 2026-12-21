// MIT, see LICENSE.
#include "plugin.cpp"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
namespace fs = std::filesystem;
static unsigned checks = 0;
#define CHECK(x)                                                                                                  \
    do {                                                                                                          \
        ++checks;                                                                                                 \
        if (!(x)) throw std::runtime_error(std::to_string(__LINE__) + " " + #x);                                  \
    } while (0)
static void Put(const fs::path &p, const std::string &s) {
    std::ofstream f(p, std::ios::binary);
    f << s;
    f.close();
    CHECK(!!f);
}
static std::string Read(const fs::path &p) {
    std::ifstream f(p, std::ios::binary);
    CHECK(!!f);
    return std::string(std::istreambuf_iterator<char>(f), {});
}
struct WslTest {
    struct Fake {
        std::vector<std::string> names, ids, icons;
        std::vector<uint32_t> caps;
        std::vector<PulseVfsMountHandle> removed;
        std::string opened, value;
        uint64_t version = 0;
        static std::string Text(PulseStringView x) { return {x.data ? x.data : "", x.length}; }
        PulseStatus Reply(PulseResourcesCompletionFn done, void *user, PulseResourcesRequestId *id, bool writing) {
            *id = version + 1;
            PulseSetting entry{View("allow_replace"), View(value)};
            PulseResourcesReply r{};
            r.size = sizeof(r);
            r.status = PULSE_OK;
            r.request_id = *id;
            r.operation = writing ? PULSE_RESOURCES_SETTINGS_SET : PULSE_RESOURCES_SETTINGS_GET;
            r.settings = {version, &entry, value.empty() ? 0u : 1u, 0u};
            done(user, &r);
            return PULSE_OK;
        }
        PulseHostV1 MakeHost() {
            PulseHostV1 host{sizeof(PulseHostV1), 1, this, nullptr};
            host.query_interface = [](void *c, PulseStringView name, uint32_t version, void *out,
                                      uint32_t size) -> PulseStatus {
                if (version != 1 || !out) return PULSE_ERROR_UNAVAILABLE;
                if (Text(name) == PULSE_RESOURCES_INTERFACE_NAME && size >= sizeof(PulseResourcesV1)) {
                    PulseResourcesV1 api{};
                    api.size = sizeof(api);
                    api.version = 1;
                    api.context = c;
                    api.settings_get = [](void *ctx, PulseResourcesCompletionFn cb, void *u,
                                          PulseResourcesRequestId *req) -> PulseStatus {
                        return static_cast<Fake *>(ctx)->Reply(cb, u, req, false);
                    };
                    api.settings_set = [](void *ctx, PulseStringView key, PulseStringView val, uint32_t del,
                                          uint64_t expected, PulseResourcesCompletionFn cb, void *u,
                                          PulseResourcesRequestId *req) -> PulseStatus {
                        auto &self = *static_cast<Fake *>(ctx);
                        if (Text(key) != "allow_replace" || del || self.version != expected)
                            return PULSE_ERROR_STATE;
                        self.value = Text(val);
                        ++self.version;
                        return self.Reply(cb, u, req, true);
                    };
                    *static_cast<PulseResourcesV1 *>(out) = api;
                    return PULSE_OK;
                }
                return PULSE_ERROR_UNAVAILABLE;
            };
            return host;
        }
        PulseVfsV1 MakeVfs() {
            PulseVfsV1 vfs{};
            vfs.size = sizeof(vfs);
            vfs.version = 1;
            vfs.context = this;
            vfs.register_mount = [](void *ctx, const PulseVfsMountDesc *d,
                                    PulseVfsMountHandle *handle) -> PulseStatus {
                if (!d->modify || !d->extract_items || !d->extract_file || !d->stat || !d->list_dir)
                    return PULSE_ERROR_STATE;
                auto &self = *static_cast<Fake *>(ctx);
                self.ids.push_back(Text(d->mount_id));
                self.names.push_back(Text(d->display_name));
                self.icons.push_back(Text(d->icon_glyph));
                self.caps.push_back(d->capabilities);
                *handle = self.names.size();
                return PULSE_OK;
            };
            vfs.open_path = [](void *ctx, PulseVfsMountHandle h, PulseStringView path,
                               uint32_t mode) -> PulseStatus {
                auto &self = *static_cast<Fake *>(ctx);
                if (h < 1 || h > self.ids.size() || mode != PULSE_VFS_OPEN_CURRENT_TAB)
                    return PULSE_ERROR_ARGUMENT;
                self.opened = VfsClient::FormatUri("pulse.wsl", self.ids[h - 1], Text(path));
                return PULSE_OK;
            };
            vfs.unregister_mount = [](void *ctx, PulseVfsMountHandle h) -> PulseStatus {
                static_cast<Fake *>(ctx)->removed.push_back(h);
                return PULSE_OK;
            };
            return vfs;
        }
    };
    static void Run() {
        Fake f;
        auto host = f.MakeHost();
        auto d = [](std::string name) { return Distro{name, Widen(name), {}, {}, 2}; };
        {
            WslFilesystem plugin(host);
            plugin.vfs_ = VfsClient(f.MakeVfs());
            plugin.RegisterDistros(
                {d("Ubuntu"), d("docker-desktop"), d("Debian"), d("PodmanDistro"), d("Bad/name"), d("Ubuntu")});
            CHECK(f.ids.size() == 2);
            CHECK(f.names[0] == "Debian" && f.names[1] == "Ubuntu");
            for (unsigned i = 0; i < 2; ++i) {
                CHECK(f.caps[i] & PULSE_VFS_CAP_SIDEBAR);
                CHECK(wsl::Wide(f.icons[i]) == L"\xE756");
                plugin.OpenMount(f.ids[i]);
                CHECK(f.opened == "pulse:vfs:pulse.wsl/" + f.ids[i]);
            }
            CHECK(plugin.Settings().Attach(plugin.HostApi()) == PULSE_OK);
            plugin.FollowCurrentFolder();
            CHECK(!plugin.options_->destructive.load());
            CHECK(plugin.Settings().SetBool("allow_replace", true) == PULSE_OK);
            CHECK(f.value == "true" && plugin.options_->destructive.load());
            plugin.OnStop();
            CHECK(f.removed.size() == 2);
            CHECK(!plugin.options_->destructive.load());
        }
        {
            WslFilesystem plugin(host);
            CHECK(plugin.Settings().Attach(plugin.HostApi()) == PULSE_OK);
            plugin.FollowCurrentFolder();
            CHECK(plugin.options_->destructive.load());
            CHECK(plugin.Settings().SetBool("allow_replace", false) == PULSE_OK);
            CHECK(f.value == "false" && !plugin.options_->destructive.load());
            f.value = "invalid";
            CHECK(plugin.Settings().Reload() == PULSE_OK);
            CHECK(!plugin.options_->destructive.load());
            plugin.OnStop();
        }
    }
};

int main() try {
    WslTest::Run();
    CHECK(ProviderCaps() & PULSE_VFS_CAP_SIDEBAR);
    CHECK(wsl::Wide(kTerminal) == L"\xE756");
    CHECK(UniqueMountId("Debian", {}) == "Debian");
    CHECK(UniqueMountId("Debian", {"Debian"}) == "Debian-2");
    CHECK(UniqueMountId(std::string(65, 'x'), {std::string(64, 'x')}).size() == 64);
    CHECK(!Usable({"docker-desktop", L"docker-desktop", {}, {}, 2}));
    CHECK(Usable({"Ubuntu", L"Ubuntu", {}, {}, 2}));
    CHECK(!Usable({"../x", L"../x", {}, {}, 2}));
    CHECK(UncPath(L"Ubuntu", "home/user") == L"\\\\wsl.localhost\\Ubuntu\\home\\user");
    for (const char *bad : {"", "..", "a/../b", "a//b", "a:stream", "/x", "a\\file", "NUL", "x.", "x ",
                            ".pulse-wsl-hidden", "bad/\xff"})
        CHECK(!wsl::ValidRel(bad));
    CHECK(!wsl::ValidRel(std::string("a\0b", 3)));
    CHECK(wsl::ValidRel("home/麦子/文件.txt"));
    const auto dir = fs::current_path() / wsl::Leaf(wsl::Temp(L"."));
    CHECK(fs::create_directory(dir));
    auto path = dir / L"test";
    CHECK(fs::create_directory(path));
    auto opt = std::make_shared<wsl::Options>();
    wsl::Transfer t(path.wstring(), opt);
    const auto in = dir / L"input";
    auto name = Narrow(in.wstring());
    Put(in, "new!");
    Put(path / "a", "old");
    VfsChange put{PULSE_VFS_CHANGE_PUT, "a", name, {}}, add{PULSE_VFS_CHANGE_PUT, "b", name, {}},
        erase{PULSE_VFS_CHANGE_DELETE, "a", {}, {}}, rename{PULSE_VFS_CHANGE_RENAME, "a", {}, "b"},
        undo{PULSE_VFS_CHANGE_RESTORE, {}, {}, {}};
    CHECK(t.Modify({add, erase}, {}) != PULSE_OK);
    CHECK(!fs::exists(path / "b"));
    CHECK(t.Modify({put}, {}) != PULSE_OK);
    CHECK(t.Modify({erase}, {}) != PULSE_OK);
    CHECK(Read(path / "a") == "old");
    CHECK(t.Modify({add}, {}) == PULSE_OK);
    CHECK(Read(path / "b") == "new!");
    CHECK(t.Modify({rename}, {}) != PULSE_OK);
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(!fs::exists(path / "b"));
    CHECK(t.Modify({rename}, {}) == PULSE_OK);
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(Read(path / "a") == "old");
    opt->destructive = true;
    CHECK(t.Modify({put, add}, {}) == PULSE_OK);
    CHECK(Read(path / "a") == "new!" && Read(path / "b") == "new!");
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(Read(path / "a") == "old" && !fs::exists(path / "b"));
    CHECK(t.Modify({erase}, {}) == PULSE_OK);
    CHECK(!fs::exists(path / "a"));
    opt->destructive = false;
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(Read(path / "a") == "old");
    CHECK(t.Modify({undo}, {}) != PULSE_OK);
    opt->destructive = true;
    Put(path / "b", "old b");
    CHECK(t.Modify({rename}, {}) == PULSE_OK);
    CHECK(Read(path / "b") == "old");
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(Read(path / "a") == "old" && Read(path / "b") == "old b");
    CHECK(t.Modify({put, put}, {}) != PULSE_OK);
    CHECK(t.Modify({undo, put}, {}) != PULSE_OK);
    Put(in, std::string(2 * 1024 * 1024, 'x'));
    unsigned calls = 0;
    PulseVfsCancelToken tok{&calls, [](void *p) -> uint32_t { return ++*static_cast<unsigned *>(p) > 6; }};
    PulseVfsOperation raw{};
    raw.size = sizeof(raw);
    raw.cancel = &tok;
    CHECK(t.Modify({put}, VfsOperation{&raw}) != PULSE_OK);
    CHECK(Read(path / "a") == "old");
    CHECK(std::distance(fs::directory_iterator(path), fs::directory_iterator{}) == 2);
    auto missing = Narrow((dir / L"missing").wstring());
    CHECK(t.Modify({erase, {PULSE_VFS_CHANGE_PUT, "missing", missing, {}}}, {}) != PULSE_OK);
    CHECK(Read(path / "a") == "old");
    CHECK(t.Modify({put}, {}) == PULSE_OK);
    Put(path / "a", "external");
    CHECK(t.Modify({undo}, {}) != PULSE_OK);
    CHECK(Read(path / "a") == "external");
    CHECK(fs::create_directory(path / "tree"));
    Put(path / "tree" / "child", "x");
    CHECK(t.Modify({{PULSE_VFS_CHANGE_DELETE, "tree", {}, {}}}, {}) == PULSE_OK);
    CHECK(!fs::exists(path / "tree"));
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(Read(path / "tree" / "child") == "x");
    CHECK(!wsl::Component(L"CON .txt"));
    std::set<wsl::Path, wsl::LessPath> overlap;
    CHECK(wsl::Separate(overlap, L"root\\aa\\item"));
    CHECK(!wsl::Separate(overlap, L"root\\aa"));
    CHECK(!wsl::Separate(overlap, L"ROOT\\aa\\item\\child"));
    CHECK(wsl::Separate(overlap, L"root\\a"));
    CHECK(!wsl::Separate(overlap, L"root\\a"));
    // Failure in the second commit step must restore the first item as well.
    {
        wsl::Handle locked(
            CreateFileW((path / "b").c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr));
        CHECK(locked);
        CHECK(t.Modify({erase, {PULSE_VFS_CHANGE_DELETE, "b", {}, {}}}, {}) != PULSE_OK);
        CHECK(Read(path / "a") == "external");
        CHECK(Read(path / "b") == "old b");
    }
    CHECK(t.Modify({erase}, {}) == PULSE_OK);
    Put(path / "a", "other");
    CHECK(t.Modify({undo}, {}) != PULSE_OK);
    CHECK(Read(path / "a") == "other");
    CHECK(fs::remove(path / "a"));
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(Read(path / "a") == "external");
    CHECK(t.Modify({{PULSE_VFS_CHANGE_PUT, "fromWSL", R"(\\wsl.localhost\Ubuntu\home)", {}}}, {}) != PULSE_OK);
    CHECK(fs::create_directory(dir / "source"));
    Put(dir / "source" / "extra.txt", "new child");
    const auto other = Narrow((dir / "source").wstring());
    CHECK(t.Modify({{PULSE_VFS_CHANGE_PUT, "tree", other, {}}}, {}) != PULSE_OK);
    CHECK(Read(path / "tree" / "child") == "x");
    CHECK(t.Modify({{PULSE_VFS_CHANGE_PUT, "newtree", other, {}}}, {}) == PULSE_OK);
    CHECK(Read(path / "newtree" / "extra.txt") == "new child");
    CHECK(t.Modify({undo}, {}) == PULSE_OK);
    CHECK(!fs::exists(path / "newtree"));
    CHECK(fs::canonical(dir).parent_path() == fs::canonical(fs::current_path()));
    fs::remove_all(dir);
    std::cout << checks << " checks passed\n";
    return 0;
} catch (const std::exception &e) {
    std::cerr << e.what() << "\n";
    return 1;
}

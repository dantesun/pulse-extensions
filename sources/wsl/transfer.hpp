// MIT, original plugin (c) 2026 lkaiiu. Pulse maintenance changes, see LICENSE.
#pragma once
#include <windows.h>
#include <pulse/client.hpp>
#include <objbase.h>
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <functional>
#include <limits>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <string_view>
#include <vector>

namespace wsl {
using pulse::sdk::VfsChange;
using pulse::sdk::VfsOperation;
using Path = std::wstring;
using Cancel = std::function<bool()>;

inline bool Component(std::wstring_view value) {
    if (value.empty() || value.size() > 255 || value.back() == L'.' || value.back() == L' ' ||
        value.find_first_of(L"/\\:*?\"<>|") != value.npos)
        return false;
    for (const auto c : value)
        if (c < 32) return false;
    auto stem = value.substr(0, value.find(L'.'));
    while (!stem.empty() && stem.back() == L' ')
        stem.remove_suffix(1);
    auto equal = [](std::wstring_view a, std::wstring_view b) {
        return a.size() == b.size() && CompareStringOrdinal(a.data(), static_cast<int>(a.size()), b.data(),
                                                            static_cast<int>(b.size()), TRUE) == CSTR_EQUAL;
    };
    for (const auto *reserved : {L"CON", L"PRN", L"AUX", L"NUL", L"CONIN$", L"CONOUT$"})
        if (equal(stem, reserved)) return false;
    if (stem.size() == 4 && (equal(stem.substr(0, 3), L"COM") || equal(stem.substr(0, 3), L"LPT")) &&
        std::wstring_view(L"0123456789¹²³").find(stem[3]) != std::wstring_view::npos)
        return false;
    return !(value.size() >= 11 && equal(value.substr(0, 11), L".pulse-wsl-"));
}

inline Path Wide(std::string_view v) {
    if (v.empty() || v.size() > 32767 || v.find('\0') != v.npos) return {};
    const auto size = static_cast<int>(v.size());
    const int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, v.data(), size, nullptr, 0);
    if (n <= 0) return {};
    Path s(static_cast<size_t>(n), L'\0');
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, v.data(), size, s.data(), n) != n) return {};
    return s;
}
inline std::string Utf8(std::wstring_view v) {
    if (v.empty() || v.size() > 32767) return {};
    const auto len = static_cast<int>(v.size());
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, v.data(), len, nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string s(static_cast<size_t>(n), '\0');
    if (WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, v.data(), len, s.data(), n, nullptr, nullptr) != n)
        return {};
    return s;
}
inline bool ValidRel(std::string_view v) {
    if (v.empty() || v.size() > 32000) return false;
    for (;;) {
        const auto end = v.find('/');
        auto part = v.substr(0, end);
        if (part.size() > 255 || !Component(Wide(part))) return false;
        if (end == v.npos) return true;
        v.remove_prefix(end + 1);
    }
}
inline Path Join(const Path &parent, std::wstring_view leaf) {
    auto path = parent;
    if (!path.empty() && path.back() != L'\\') path += L'\\';
    path.append(leaf);
    return path;
}
inline Path Parent(const Path &path) {
    return path.substr(0, path.find_last_of(L'\\'));
}
inline Path Leaf(const Path &path) {
    return path.substr(path.find_last_of(L'\\') + 1);
}
inline Path Target(const Path &root, std::string_view rel) {
    if (!ValidRel(rel)) return {};
    Path s = Wide(rel);
    std::replace(s.begin(), s.end(), L'/', L'\\');
    return Join(root, s);
}
inline bool Cancelled(const Cancel &stop) {
    return stop && stop();
}
struct Handle {
    HANDLE value;
    explicit Handle(HANDLE h) noexcept : value(h) {}
    Handle(const Handle &) = delete;
    Handle &operator=(const Handle &) = delete;
    ~Handle() {
        if (value != INVALID_HANDLE_VALUE) CloseHandle(value);
    }
    bool Close() {
        const auto h = value;
        value = INVALID_HANDLE_VALUE;
        return CloseHandle(h) != 0;
    }
    explicit operator bool() const { return value != INVALID_HANDLE_VALUE; }
};
struct Find {
    HANDLE value;
    ~Find() {
        if (value != INVALID_HANDLE_VALUE) FindClose(value);
    }
};

enum class Kind { Missing, File, Dir, Block };
inline Kind Inspect(const Path &path) {
    auto a = GetFileAttributesW(path.c_str());
    if (a == INVALID_FILE_ATTRIBUTES) return GetLastError() == ERROR_FILE_NOT_FOUND ? Kind::Missing : Kind::Block;
    if (a & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DEVICE)) return Kind::Block;
    return a & FILE_ATTRIBUTE_DIRECTORY ? Kind::Dir : Kind::File;
}
// Do not follow directory links (including intermediate WSL paths and junctions).
inline bool ParentsOK(const Path &root, const Path &full) {
    if (root.empty() || full.size() <= root.size() + 1 || full.compare(0, root.size(), root) != 0 ||
        full[root.size()] != L'\\' || full.size() >= 32760)
        return false;
    // A UNC share root itself cannot be queried by GetFileAttributes on all providers.
    for (auto pos = full.find(L'\\', root.size() + 1); pos != Path::npos; pos = full.find(L'\\', pos + 1)) {
        if (Inspect(full.substr(0, pos)) != Kind::Dir) return false;
    }
    return true;
}
inline bool Enumerate(const Path &parent, const Cancel &stop, const std::function<bool(const Path &)> &item) {
    if (Cancelled(stop)) return false;
    WIN32_FIND_DATAW data{};
    Find f{
        FindFirstFileExW(Join(parent, L"*").c_str(), FindExInfoBasic, &data, FindExSearchNameMatch, nullptr, 0)};
    if (f.value == INVALID_HANDLE_VALUE) {
        const auto err = GetLastError();
        return err == ERROR_FILE_NOT_FOUND || err == ERROR_NO_MORE_FILES;
    }
    do {
        if (Cancelled(stop)) return false;
        if (wcscmp(data.cFileName, L".") == 0 || wcscmp(data.cFileName, L"..") == 0) continue;
        if (!Component(data.cFileName) || (data.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
            !item(Join(parent, data.cFileName)))
            return false;
    } while (FindNextFileW(f.value, &data));
    return GetLastError() == ERROR_NO_MORE_FILES;
}

// Only remove a tree that this operation owns. Never clear read-only attributes.
inline bool ClearOwn(const Path &file, int depth = 0) {
    if (depth > 128) return false;
    switch (Inspect(file)) {
    case Kind::Missing:
        return true;
    case Kind::File:
        return DeleteFileW(file.c_str()) != 0;
    case Kind::Dir:
        if (!Enumerate(file, {}, [&](const Path &sub) { return ClearOwn(sub, depth + 1); })) return false;
        return RemoveDirectoryW(file.c_str()) != 0;
    default:
        return false;
    }
}
inline bool CopyStream(const Path &from, const Path &to, const Cancel &stop) {
    if (Cancelled(stop) || Inspect(from) != Kind::File) return false;
    // Only the default data stream is portable across the WSL 9P boundary.
    Handle input(CreateFileW(from.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING,
                             FILE_FLAG_SEQUENTIAL_SCAN | FILE_FLAG_OPEN_REPARSE_POINT, nullptr));
    if (!input || GetFileType(input.value) != FILE_TYPE_DISK) return false;
    BY_HANDLE_FILE_INFORMATION info{};
    if (!GetFileInformationByHandle(input.value, &info) ||
        (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)))
        return false;
    std::vector<char> buf(256 * 1024);
    Handle output(CreateFileW(to.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr));
    if (!output) return false;
    bool ok = true;
    for (;;) {
        DWORD got = 0, put = 0;
        if (Cancelled(stop) || !ReadFile(input.value, buf.data(), static_cast<DWORD>(buf.size()), &got, nullptr)) {
            ok = false;
            break;
        }
        if (!got) break;
        if (!WriteFile(output.value, buf.data(), got, &put, nullptr) || put != got) {
            ok = false;
            break;
        }
    }
    if (ok && !FlushFileBuffers(output.value)) ok = false;
    if (!output.Close()) ok = false;
    if (!ok) DeleteFileW(to.c_str());
    return ok;
}
inline bool CopyTree(const Path &from, const Path &to, const VfsOperation &op, uint64_t &count, int depth = 0) {
    if (depth > 128 || op.Cancelled() || from.size() > 32750 || to.size() > 32750) return false;
    auto kind = Inspect(from);
    if (kind == Kind::Dir) {
        if (!CreateDirectoryW(to.c_str(), nullptr)) return false;
        const bool ok = Enumerate(
            from, [&] { return op.Cancelled(); },
            [&](const Path &sub) { return CopyTree(sub, Join(to, Leaf(sub)), op, count, depth + 1); });
        if (!ok) (void)ClearOwn(to);
        return ok;
    }
    if (kind != Kind::File || !CopyStream(from, to, [&] { return op.Cancelled(); })) return false;
    op.Progress(0, 0, ++count, 0, Utf8(Leaf(from)));
    return true;
}
struct Options {
    std::atomic_uint language{0};
    std::atomic_bool destructive{false};
};
inline Path Temp(const Path &dir, const Path &label = {}) {
    GUID guid{};
    wchar_t id[40]{};
    if (FAILED(CoCreateGuid(&guid)) || !StringFromGUID2(guid, id, 40)) return {};
    // Leave a recognizable recovery name if Pulse exits before Undo.
    const auto prefix = Path(L".pulse-wsl-") + id;
    if (!label.empty() && label.size() < 160 && Utf8(label).size() <= 190) return Join(dir, prefix + L"-" + label);
    return Join(dir, prefix);
}
inline bool Move(const Path &from, const Path &to) {
    return !from.empty() && !to.empty() && MoveFileExW(from.c_str(), to.c_str(), 0) != 0;
}

// Each change owns a private same-directory slot. Renames on the same
// filesystem keep old contents available without a second copy of a VHDX.
struct State {
    DWORD attributes = 0, volume = 0, high = 0, low = 0;
    uint64_t size = 0, modified = 0;
    bool operator==(const State &) const = default;
};
inline bool ReadState(const Path &file, State &result) {
    Handle h(CreateFileW(file.c_str(), FILE_READ_ATTRIBUTES,
                         FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
                         FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS, nullptr));
    BY_HANDLE_FILE_INFORMATION info{};
    if (!h || !GetFileInformationByHandle(h.value, &info) ||
        (info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DEVICE)))
        return false;
    // 9P may derive hidden from a temporary dot name. It is not a content change.
    result = {info.dwFileAttributes & ~(FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_NORMAL),
              info.dwVolumeSerialNumber,
              info.nFileIndexHigh,
              info.nFileIndexLow,
              (uint64_t(info.nFileSizeHigh) << 32) | info.nFileSizeLow,
              (uint64_t(info.ftLastWriteTime.dwHighDateTime) << 32) | info.ftLastWriteTime.dwLowDateTime};
    return true;
}
struct Mark {
    Path suffix;
    State stamp;
    bool operator==(const Mark &) const = default;
};
using Snapshot = std::vector<Mark>;
inline bool Scan(const Path &base, const Path &item, Snapshot &snap, const Cancel &stop, int depth = 0) {
    State state;
    if (depth > 128 || snap.size() >= 100000 || Cancelled(stop) || !ReadState(item, state)) return false;
    snap.push_back({item.substr(base.size()), state});
    if (!(state.attributes & FILE_ATTRIBUTE_DIRECTORY)) return true;
    return Enumerate(item, stop, [&](const Path &sub) { return Scan(base, sub, snap, stop, depth + 1); });
}
inline bool Capture(const Path &file, Snapshot &snap, const Cancel &stop = {}) {
    snap.clear();
    if (!Scan(file, file, snap, stop)) return false;
    std::sort(snap.begin(), snap.end(), [](const Mark &a, const Mark &b) { return a.suffix < b.suffix; });
    return true;
}
inline bool Same(const Path &file, const Snapshot &snap, const Cancel &stop = {}) {
    Snapshot now;
    return Capture(file, now, stop) && now == snap;
}
struct Change {
    uint32_t kind = 0;
    Path at, source, slot, prepared;
    Snapshot old, fresh;
    bool staged = false, displaced = false, installed = false;
};
struct LessPath {
    bool operator()(const Path &a, const Path &b) const noexcept {
        return CompareStringOrdinal(a.c_str(), -1, b.c_str(), -1, TRUE) == CSTR_LESS_THAN;
    }
};
inline bool Within(const Path &child, const Path &parent) {
    if (child.size() < parent.size() || (child.size() > parent.size() && child[parent.size()] != L'\\'))
        return false;
    return CompareStringOrdinal(child.c_str(), static_cast<int>(parent.size()), parent.c_str(), -1, TRUE) ==
           CSTR_EQUAL;
}
inline bool Separate(std::set<Path, LessPath> &paths, const Path &next) {
    if (next.empty()) return false;
    for (auto i = next.find(L'\\'); i != Path::npos; i = next.find(L'\\', i + 1))
        if (paths.contains(next.substr(0, i))) return false;
    auto it = paths.lower_bound(next + L"\\");
    if (it != paths.end() && Within(*it, next)) return false;
    return paths.insert(next).second;
}
struct Journal {
    std::vector<Change> items;
    // If rollback is interrupted externally, keep remaining backups in place.
    bool UndoPartial() noexcept {
        bool ok = true;
        for (auto it = items.rbegin(); it != items.rend(); ++it) {
            auto &x = *it;
            if (x.installed) {
                auto &to = x.kind == PULSE_VFS_CHANGE_RENAME ? x.source : x.prepared;
                if (!Move(x.at, to)) {
                    ok = false;
                    continue;
                }
                x.installed = false;
                if (x.kind == PULSE_VFS_CHANGE_PUT) x.staged = true;
            }
            if (x.displaced) {
                if (Move(x.slot, x.at))
                    x.displaced = false;
                else
                    ok = false;
            }
        }
        return ok;
    }
    bool Discard(const Path &root) noexcept {
        bool ok = true;
        try {
            for (auto &x : items) {
                if (x.staged &&
                    (!ParentsOK(root, x.prepared) || !Same(x.prepared, x.fresh) || !ClearOwn(x.prepared)))
                    ok = false;
                if (x.displaced && (!ParentsOK(root, x.slot) || !Same(x.slot, x.old) || !ClearOwn(x.slot)))
                    ok = false;
            }
        } catch (...) {
            ok = false;
        }
        return ok;
    }
};
enum class Reason { Protected, Invalid, Changed, Io, Cleanup, Recovery, NoUndo };
inline PulseStatus Fail(const VfsOperation &op, Reason why, unsigned lang) {
    static constexpr const char *messages[][3] = {
        {"原件已保留。需要删除或覆盖时，请在 WSL 插件设置中开启。",
         "原件已保留。需要刪除或覆寫時，請在 WSL 外掛設定中開啟。",
         "Original kept. Enable delete and replace in WSL settings to continue."},
        {"路径、链接或操作不受支持。", "路徑、連結或操作不受支援。", "Unsupported path, link or operation."},
        {"文件已变化或目标冲突，请刷新后重试。", "檔案已變更或目標衝突，請重新整理後再試。",
         "Files changed or names conflict. Refresh and retry."},
        {"操作未完成，请检查空间、权限和文件占用。", "操作未完成，請檢查空間、權限和檔案占用。",
         "Operation stopped. Check space, permissions and open files."},
        {"请检查同目录中的 .pulse-wsl- 暂存文件。", "請檢查同目錄中的 .pulse-wsl- 暫存檔案。",
         "Check the .pulse-wsl- staging files in the same folder."},
        {"还原未完成。请保留同目录的 .pulse-wsl- 备份。", "還原未完成。請保留同目錄的 .pulse-wsl- 備份。",
         "Recovery incomplete. Keep the .pulse-wsl- backups in the same folder."},
        {"没有可撤销的 WSL 操作。", "沒有可復原的 WSL 操作。", "No WSL change available to undo."}};
    op.Message(messages[static_cast<size_t>(why)][lang < 3 ? lang : 2]);
    return PULSE_ERROR_STATE;
}
class Transfer {
    const Path root_;
    const std::shared_ptr<Options> options_;
    std::mutex mutex_;
    Journal last_;

    PulseStatus Restore(const VfsOperation &op, unsigned lang) {
        if (last_.items.empty()) return Fail(op, Reason::NoUndo, lang);
        auto stop = [&] { return op.Cancelled(); };
        for (auto &x : last_.items) {
            if (!ParentsOK(root_, x.at) ||
                (x.installed ? !Same(x.at, x.fresh, stop) : Inspect(x.at) != Kind::Missing) ||
                (x.displaced && !Same(x.slot, x.old, stop)) ||
                (x.kind == PULSE_VFS_CHANGE_RENAME &&
                 (!ParentsOK(root_, x.source) || Inspect(x.source) != Kind::Missing)) ||
                (x.kind == PULSE_VFS_CHANGE_PUT && Inspect(x.prepared) != Kind::Missing))
                return Fail(op, Reason::Changed, lang);
        }
        if (op.Cancelled()) return Fail(op, Reason::Io, lang);
        if (!last_.UndoPartial()) {
            // Undo itself is transactional. Replay already undone steps on failure.
            bool ok = true;
            for (auto &x : last_.items) {
                if (!x.displaced && !x.old.empty()) {
                    if (!Move(x.at, x.slot)) {
                        ok = false;
                        continue;
                    }
                    x.displaced = true;
                }
                if (!x.installed && x.kind != PULSE_VFS_CHANGE_DELETE) {
                    if (!Move(x.kind == PULSE_VFS_CHANGE_RENAME ? x.source : x.prepared, x.at)) {
                        ok = false;
                        continue;
                    }
                    x.installed = true;
                    x.staged = false;
                }
            }
            if (!ok) last_.items.clear();
            return Fail(op, ok ? Reason::Io : Reason::Recovery, lang);
        }
        bool cleaned = last_.Discard(root_);
        last_.items.clear();
        return cleaned ? PULSE_OK : Fail(op, Reason::Cleanup, lang);
    }

  public:
    Transfer(Path root, std::shared_ptr<Options> opts) : root_(std::move(root)), options_(std::move(opts)) {}
    // A detached mount must not perform UNC I/O on the host UI thread.
    // Backups left on unmount are retained for manual recovery, never auto-purged on a future session.
    PulseStatus Modify(const std::vector<VfsChange> &changes, const VfsOperation &op, unsigned lang = 0) {
        std::unique_lock lock(mutex_, std::try_to_lock);
        if (!lock || changes.empty() || changes.size() > 4096) return Fail(op, Reason::Invalid, lang);
        if (changes.size() == 1 && changes.front().kind == PULSE_VFS_CHANGE_RESTORE) return Restore(op, lang);
        const auto allow = options_->destructive.load();
        auto stop = [&] { return op.Cancelled() || (allow && !options_->destructive.load()); };
        Journal next;
        std::set<Path, LessPath> paths;
        size_t records = 0;
        for (auto &change : changes) {
            if (stop()) return Fail(op, Reason::Io, lang);
            auto &x = next.items.emplace_back();
            x.kind = change.kind;
            if (x.kind > PULSE_VFS_CHANGE_RENAME) return Fail(op, Reason::Invalid, lang);
            if (x.kind == PULSE_VFS_CHANGE_DELETE && !allow) return Fail(op, Reason::Protected, lang);
            x.at = Target(root_, x.kind == PULSE_VFS_CHANGE_RENAME ? change.new_rel_path : change.rel_path);
            if (!ParentsOK(root_, x.at) || !Separate(paths, x.at)) return Fail(op, Reason::Invalid, lang);
            const auto existing = Inspect(x.at);
            if (existing == Kind::Block) return Fail(op, Reason::Invalid, lang);
            if (existing != Kind::Missing) {
                if (!allow) return Fail(op, Reason::Protected, lang);
                if (!Capture(x.at, x.old, stop)) return Fail(op, Reason::Invalid, lang);
                x.slot = Temp(Parent(x.at), Leaf(x.at));
                if (x.slot.empty()) return Fail(op, Reason::Io, lang);
            } else if (x.kind == PULSE_VFS_CHANGE_DELETE)
                return Fail(op, Reason::Changed, lang);
            if (x.kind == PULSE_VFS_CHANGE_RENAME) {
                x.source = Target(root_, change.rel_path);
                if (!ParentsOK(root_, x.source) || !Separate(paths, x.source) || !Capture(x.source, x.fresh, stop))
                    return Fail(op, Reason::Invalid, lang);
                if (existing == Kind::Dir || (existing == Kind::File && Inspect(x.source) != Kind::File))
                    return Fail(op, Reason::Changed, lang);
            } else if (x.kind == PULSE_VFS_CHANGE_PUT) {
                x.source = Wide(change.source_path_utf8);
                if (x.source.empty()) return Fail(op, Reason::Invalid, lang);
                // A Windows-side WSL alias can point back into the very directory being staged.
                auto alias = x.source;
                if (alias.starts_with(L"\\\\?\\UNC\\")) alias = L"\\\\" + alias.substr(8);
                if (Within(alias, L"\\\\wsl.localhost") || Within(alias, L"\\\\wsl$"))
                    return Fail(op, Reason::Invalid, lang);
                auto sourceKind = Inspect(x.source);
                if ((sourceKind != Kind::File && sourceKind != Kind::Dir) || Within(x.at, x.source) ||
                    Within(x.source, x.at))
                    return Fail(op, Reason::Invalid, lang);
                // Never replace a directory by a partial tree and silently drop its other children.
                if (existing == Kind::Dir || (existing == Kind::File && sourceKind != Kind::File))
                    return Fail(op, Reason::Changed, lang);
                x.prepared = Temp(Parent(x.at));
                if (x.prepared.empty()) return Fail(op, Reason::Io, lang);
            }
            records += x.old.size() + x.fresh.size();
            if (records > 100000) return Fail(op, Reason::Invalid, lang);
        }
        auto rollback = [&] {
            if (!next.UndoPartial()) return Fail(op, Reason::Recovery, lang);
            return Fail(op, next.Discard(root_) ? Reason::Io : Reason::Cleanup, lang);
        };
        try {
            uint64_t count = 0;
            for (auto &x : next.items) {
                if (x.kind != PULSE_VFS_CHANGE_PUT) continue;
                if (stop() || !CopyTree(x.source, x.prepared, op, count)) return rollback();
                if (!Capture(x.prepared, x.fresh)) {
                    (void)ClearOwn(x.prepared);
                    return rollback();
                }
                x.staged = true;
                records += x.fresh.size();
                if (records > 100000) return rollback();
            }
            for (auto &x : next.items) {
                if (stop() || !ParentsOK(root_, x.at)) return rollback();
                if (!x.old.empty()) {
                    if (!Same(x.at, x.old, stop) || !Move(x.at, x.slot)) return rollback();
                    x.displaced = true;
                    if (!Same(x.slot, x.old, stop)) return rollback();
                }
                if (x.kind != PULSE_VFS_CHANGE_DELETE) {
                    const auto &from = x.kind == PULSE_VFS_CHANGE_RENAME ? x.source : x.prepared;
                    if (stop() || !ParentsOK(root_, from) || !Same(from, x.fresh, stop) || !Move(from, x.at))
                        return rollback();
                    x.installed = true;
                    x.staged = false;
                }
            }
            if (stop()) return rollback();
        } catch (...) {
            return rollback();
        }
        const auto cleaned = last_.Discard(root_);
        last_ = std::move(next);
        if (!cleaned)
            op.Message(lang == 2 ? "Older backup retained in this folder." : "上一批备份已保留在原目录。");
        return PULSE_OK;
    }
};
} // namespace wsl

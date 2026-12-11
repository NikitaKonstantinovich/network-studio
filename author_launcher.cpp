#include "author_launcher.h"
#include <cstdlib>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#include <process.h>
#else
#include <unistd.h>
#endif

namespace fs=std::filesystem;
namespace studio {
// Recognize the top-level format tag without feeding a large legacy graph
// through a second JSON parser. The selected loader validates the entire file.
bool is_author_document(const fs::path& path) {
    std::ifstream in(path,std::ios::binary);
    char ch;
    int depth=0;
    std::string field;
    while(in.get(ch)) {
        if(ch=='{' || ch=='['){++depth;continue;}
        if(ch=='}' || ch==']'){if(--depth<=0)break;continue;}
        if(ch!='"')continue;
        field.clear();
        while(in.get(ch) && ch!='"') {
            if(ch=='\\' && !in.get(ch))return false;
            if(depth==1 && field.size()<32)field+=ch;
        }
        if(depth==1 && field=="schema" && (in>>std::ws).peek()==':')return false;
        if(depth!=1 || field!="format")continue;
        in>>std::ws;
        if(in.peek()!=':')continue;
        in.get();in>>std::ws;
        if(in.get()!='"')return false;
        field.clear();
        while(in.get(ch) && ch!='"' && field.size()<32)field+=ch;
        return field=="studio-author-1" || field=="studio-maze-1" || field=="studio-mnist-1" || field=="studio-author-checkpoint-1";
    }
    return false;
}

#ifdef _WIN32
static fs::path script_path() {
    std::wstring filename(32768,L'\0');
    DWORD n=GetModuleFileNameW(nullptr,filename.data(),DWORD(filename.size()));
    if(!n || n>=filename.size())throw std::runtime_error("Cannot locate Network Studio.");
    filename.resize(n);
    auto script=fs::path(filename).parent_path()/L"studio_models"/L"app.py";
    if(!fs::exists(script))throw std::runtime_error("Install studio_models beside network_studio.exe.");
    return script;
}
static std::wstring quote(const std::wstring& arg) {
    // MSVCRT argument parsing doubles backslashes before quotes and end quotes.
    std::wstring out=L"\"";
    size_t slashes=0;
    for(auto c:arg) {
        if(c==L'\\'){++slashes;continue;}
        out.append(c==L'"'?2*slashes+1:slashes,L'\\');slashes=0;out+=c;
    }
    out.append(2*slashes,L'\\');return out+L'"';
}
struct EditorProcess {
    HANDLE job=nullptr,process=nullptr;
    ~EditorProcess(){if(job)CloseHandle(job);if(process)CloseHandle(process);}
};
static int launch(std::vector<std::wstring> args,bool gui) {
    static EditorProcess editor;
    if(gui && editor.process && WaitForSingleObject(editor.process,0)==WAIT_TIMEOUT)
        throw std::runtime_error("Редактор уже открыт. Используйте в его окне кнопку «Библиотека моделей…», «Свои уравнения MNIST…» или «Открыть…».");
    const auto script=script_path();
    std::wstring python=L"python.exe";
    DWORD size=GetEnvironmentVariableW(L"NETWORK_STUDIO_PYTHON",nullptr,0);
    if(size) {
        std::wstring configured(size,L'\0');
        DWORD length=GetEnvironmentVariableW(L"NETWORK_STUDIO_PYTHON",configured.data(),size);
        if(length>0 && length<size){configured.resize(length);python=std::move(configured);}
    }
    const auto bundled=script.parent_path().parent_path()/L"runtime"/L"python.exe";
    if(!size && fs::is_regular_file(bundled)) {
        python=bundled.wstring();
    } else if(!size && !args.empty() && args.front()==L"editor") {
        auto parent=script.parent_path().parent_path();
        for(int i=0;i<3 && parent!=parent.root_path();++i,parent=parent.parent_path()) {
            for(const auto& env : {parent/L"genn-env",parent/L"build"/L"genn-env"}) {
                const auto candidate=env/L"Scripts"/L"python.exe";
                if(fs::is_regular_file(candidate)) { python=candidate.wstring();break; }
            }
            if(python!=L"python.exe")break;
        }
    }
    std::wstring cmd=quote(python)+L" -X utf8 "+quote(script.wstring());
    for(const auto& arg:args)cmd+=L" "+quote(arg);
    STARTUPINFOW start{};start.cb=sizeof(start);PROCESS_INFORMATION process{};
    HANDLE job=CreateJobObjectW(nullptr,nullptr);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if(!job || !SetInformationJobObject(job,JobObjectExtendedLimitInformation,&limits,sizeof(limits))) {
        if(job)CloseHandle(job);
        throw std::runtime_error("Cannot create model worker job.");
    }
    if(!CreateProcessW(nullptr,cmd.data(),nullptr,nullptr,!gui,CREATE_SUSPENDED|(gui?CREATE_NO_WINDOW:0),
                       nullptr,nullptr,&start,&process)) {
        CloseHandle(job);throw std::runtime_error("Cannot start Python. Set NETWORK_STUDIO_PYTHON to python.exe.");
    }
    if(!AssignProcessToJobObject(job,process.hProcess) || ResumeThread(process.hThread)==DWORD(-1)) {
        TerminateProcess(process.hProcess,1);CloseHandle(process.hThread);CloseHandle(process.hProcess);CloseHandle(job);
        throw std::runtime_error("Cannot supervise model worker process.");
    }
    CloseHandle(process.hThread);
    if(gui) {
        if(editor.job)CloseHandle(editor.job);
        if(editor.process)CloseHandle(editor.process);
        editor.job=job;editor.process=process.hProcess;return 0;
    }
    WaitForSingleObject(process.hProcess,INFINITE);
    DWORD code=1;GetExitCodeProcess(process.hProcess,&code);CloseHandle(process.hProcess);CloseHandle(job);
    return int(code);
}
void open_author_editor(const fs::path& path, bool equations) {
    std::vector<std::wstring> args={L"editor"};
    if(equations)args.push_back(L"--equations");
    if(!path.empty()){args.push_back(L"--config");args.push_back(fs::absolute(path).wstring());}
    launch(std::move(args),true);
}
void open_model_library() {
    launch({L"editor",L"--library"},true);
}
void verify_author_editor(const fs::path& directory) {
    if(launch({L"editor",L"--verify",fs::absolute(directory).wstring()},false)!=0)
        throw std::runtime_error("Author editor verification failed; see author-error.txt.");
}
#else
void open_author_editor(const fs::path&, bool) {throw std::runtime_error("Native GUI requires Windows.");}
void open_model_library() {throw std::runtime_error("Native GUI requires Windows.");}
#endif

bool author_cli(int argc,char** argv,int& exit_code) {
    bool author=false,native=false;
    std::vector<std::string> args;
    for(int i=1;i<argc;++i) {
        std::string arg=argv[i];
        if(arg=="--author"){author=true;continue;}
        if(arg=="--devices" || arg=="--experiment" || arg=="--author-editor")author=true;
        if(arg=="--resume" && i+1<argc && fs::u8path(argv[i+1]).extension()==".json" && is_author_document(fs::u8path(argv[i+1])))author=true;
        if(arg=="--config" && i+1<argc && is_author_document(fs::u8path(argv[i+1])))author=true;
        if(arg=="--backend" && i+1<argc) {
            if(std::string(argv[i+1])=="native"){native=true;++i;continue;}
            author=true;
        }
        args.push_back(arg);
    }
    if(!author)return false;
    if(native)throw std::runtime_error("Native CPU cannot execute author equations; use reference or genn.");
    if(!args.empty() && args[0]=="--author-editor")args[0]="editor";
#ifdef _WIN32
    std::vector<std::wstring> wide;
    for(const auto& a:args)wide.push_back(fs::u8path(a).wstring());
    exit_code=launch(std::move(wide),false);
#else
    const char* python=std::getenv("NETWORK_STUDIO_PYTHON");
    std::string script=std::string(STUDIO_MODELS_SOURCE)+"/app.py";
    std::vector<const char*> command={python?python:"python3","-X","utf8",script.c_str()};
    for(const auto& a:args)command.push_back(a.c_str());
    command.push_back(nullptr);
    execvp(command[0],const_cast<char* const*>(command.data()));
    throw std::runtime_error("Cannot launch the author model Python interpreter.");
#endif
    return true;
}
}

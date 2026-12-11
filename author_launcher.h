#pragma once
#include <filesystem>
namespace studio {
bool is_author_document(const std::filesystem::path& path);
void open_author_editor(const std::filesystem::path& path={}, bool equations=false);
void open_model_library();
void verify_author_editor(const std::filesystem::path& directory);
bool author_cli(int argc,char** argv,int& exit_code);
}

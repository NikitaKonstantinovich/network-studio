file(GLOB_RECURSE assets RELATIVE "${SOURCE}/studio_models"
    "${SOURCE}/studio_models/*.py" "${SOURCE}/studio_models/*.json" "${SOURCE}/studio_models/*.npz"
    "${SOURCE}/studio_models/*.cpp" "${SOURCE}/studio_models/*.cu" "${SOURCE}/studio_models/*.h"
    "${SOURCE}/studio_models/*.html" "${SOURCE}/studio_models/*.png" "${SOURCE}/studio_models/*.svg" "${SOURCE}/studio_models/*.txt" "${SOURCE}/studio_models/*.md" "${SOURCE}/studio_models/*.ps1")
foreach(asset IN LISTS assets)
    configure_file("${SOURCE}/studio_models/${asset}" "${DEST}/${asset}" COPYONLY)
endforeach()
execute_process(COMMAND git -C "${SOURCE}" rev-parse HEAD OUTPUT_VARIABLE revision
                OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
if(NOT revision)
    set(revision "source archive")
endif()
file(WRITE "${DEST}/version.txt" "${revision}\n")

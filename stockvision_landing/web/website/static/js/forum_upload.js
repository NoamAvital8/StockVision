(function () {
  "use strict";

  const pickerDefinitions = [
    {
      rootSelector: "[data-forum-image-picker]",
      inputSelector: "[data-forum-image-input]",
      previewSelector: "[data-forum-image-preview]",
      mediaSelector: "[data-forum-image-preview-image]",
      nameSelector: "[data-forum-image-name]",
      statusSelector: "[data-forum-image-status]",
      changeSelector: "[data-forum-image-change]",
      removeSelector: "[data-forum-image-remove]",
      selectedText: "התמונה נבחרה. ניתן להחליף או להסיר אותה לפני הפרסום.",
      emptyText: "לא נבחרה תמונה.",
      removedText: "התמונה הוסרה מהדיון.",
      oversizedText: "התמונה גדולה מדי.",
    },
    {
      rootSelector: "[data-forum-video-picker]",
      inputSelector: "[data-forum-video-input]",
      previewSelector: "[data-forum-video-preview]",
      mediaSelector: "[data-forum-video-preview-video]",
      nameSelector: "[data-forum-video-name]",
      statusSelector: "[data-forum-video-status]",
      changeSelector: "[data-forum-video-change]",
      removeSelector: "[data-forum-video-remove]",
      selectedText: "הווידאו נבחר. ניתן להחליף או להסיר אותו לפני הפרסום.",
      emptyText: "לא נבחר וידאו.",
      removedText: "הווידאו הוסר מהדיון.",
      oversizedText: "הווידאו גדול מ-1MB ולכן לא ניתן לצרף אותו.",
    },
  ];

  const pickers = pickerDefinitions.map(createPicker).filter(Boolean);
  if (!pickers.length) {
    return;
  }

  /** Resolve one upload picker and its controls. */
  function createPicker(definition) {
    const root = document.querySelector(definition.rootSelector);
    if (!root) {
      return null;
    }
    const picker = {
      root: root,
      input: root.querySelector(definition.inputSelector),
      preview: root.querySelector(definition.previewSelector),
      media: root.querySelector(definition.mediaSelector),
      name: root.querySelector(definition.nameSelector),
      status: root.querySelector(definition.statusSelector),
      changeButton: root.querySelector(definition.changeSelector),
      removeButton: root.querySelector(definition.removeSelector),
      definition: definition,
      previewUrl: "",
      maxBytes: Number(root.dataset.maxBytes || "0"),
    };
    if (!picker.input || !picker.preview || !picker.media || !picker.name
        || !picker.status || !picker.changeButton || !picker.removeButton) {
      return null;
    }
    return picker;
  }

  /** Clear one selected file and release its browser object URL. */
  function clearPicker(picker, clearInput) {
    if (picker.previewUrl) {
      URL.revokeObjectURL(picker.previewUrl);
      picker.previewUrl = "";
    }
    picker.media.removeAttribute("src");
    if (typeof picker.media.load === "function") {
      picker.media.load();
    }
    picker.name.textContent = "";
    picker.preview.hidden = true;
    if (clearInput) {
      picker.input.value = "";
    }
  }

  /** Clear the other attachment type so one discussion has one media file. */
  function clearOtherPickers(selectedPicker) {
    pickers.forEach(function (picker) {
      if (picker === selectedPicker) {
        return;
      }
      clearPicker(picker, true);
      picker.status.textContent = picker.definition.emptyText;
    });
  }

  /** Display a selected image or video with a temporary local URL. */
  function showSelection(picker, file) {
    if (picker.maxBytes > 0 && file.size > picker.maxBytes) {
      clearPicker(picker, true);
      picker.status.textContent = picker.definition.oversizedText;
      return;
    }
    clearOtherPickers(picker);
    clearPicker(picker, false);
    picker.previewUrl = URL.createObjectURL(file);
    picker.media.src = picker.previewUrl;
    picker.name.textContent = file.name;
    picker.preview.hidden = false;
    picker.status.textContent = picker.definition.selectedText;
  }

  pickers.forEach(function (picker) {
    picker.input.addEventListener("change", function () {
      const selectedFile = picker.input.files && picker.input.files[0];
      if (!selectedFile) {
        clearPicker(picker, false);
        picker.status.textContent = picker.definition.emptyText;
        return;
      }
      showSelection(picker, selectedFile);
    });
    picker.changeButton.addEventListener("click", function () {
      picker.input.click();
    });
    picker.removeButton.addEventListener("click", function () {
      clearPicker(picker, true);
      picker.status.textContent = picker.definition.removedText;
      picker.input.focus();
    });
  });

  window.addEventListener("pagehide", function () {
    pickers.forEach(function (picker) {
      clearPicker(picker, false);
    });
  });
})();

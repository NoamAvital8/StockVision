(function () {
  "use strict";

  const picker = document.querySelector("[data-forum-image-picker]");
  if (!picker) {
    return;
  }

  const input = picker.querySelector("[data-forum-image-input]");
  const preview = picker.querySelector("[data-forum-image-preview]");
  const previewImage = picker.querySelector("[data-forum-image-preview-image]");
  const imageName = picker.querySelector("[data-forum-image-name]");
  const status = picker.querySelector("[data-forum-image-status]");
  const changeButton = picker.querySelector("[data-forum-image-change]");
  const removeButton = picker.querySelector("[data-forum-image-remove]");
  let previewUrl = "";

  if (!input || !preview || !previewImage || !imageName || !status
      || !changeButton || !removeButton) {
    return;
  }

  /**
   * Clear the selected-image preview and release its temporary browser URL.
   * @returns {void} Nothing.
   */
  function clearPreview() {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
      previewUrl = "";
    }
    previewImage.removeAttribute("src");
    imageName.textContent = "";
    preview.hidden = true;
  }

  /**
   * Display the image and filename currently selected for the new post.
   * @param {File} file - The browser-selected image file to preview.
   * @returns {void} Nothing.
   */
  function showSelectedImage(file) {
    clearPreview();
    previewUrl = URL.createObjectURL(file);
    previewImage.src = previewUrl;
    imageName.textContent = file.name;
    preview.hidden = false;
    status.textContent = "התמונה נבחרה. ניתן להחליף או להסיר אותה לפני הפרסום.";
  }

  /**
   * Synchronize the preview after the file input selection changes.
   * @returns {void} Nothing.
   */
  function handleImageSelection() {
    const selectedFile = input.files && input.files[0];
    if (!selectedFile) {
      clearPreview();
      status.textContent = "לא נבחרה תמונה.";
      return;
    }
    showSelectedImage(selectedFile);
  }

  /**
   * Reopen the native picker so the author can replace the selected image.
   * @returns {void} Nothing.
   */
  function chooseReplacementImage() {
    input.click();
  }

  /**
   * Remove the selected image from both the form field and preview.
   * @returns {void} Nothing.
   */
  function removeSelectedImage() {
    input.value = "";
    clearPreview();
    status.textContent = "התמונה הוסרה מהפוסט.";
    input.focus();
  }

  /**
   * Release the temporary preview URL when the page is discarded.
   * @returns {void} Nothing.
   */
  function releasePreviewUrl() {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
  }

  input.addEventListener("change", handleImageSelection);
  changeButton.addEventListener("click", chooseReplacementImage);
  removeButton.addEventListener("click", removeSelectedImage);
  window.addEventListener("pagehide", releasePreviewUrl);
})();

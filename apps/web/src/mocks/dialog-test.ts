// jsdom has no native <dialog> methods. Browser tests cover modal focus management.
export function installTestDialog() {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
    this.querySelector("button")?.focus();
  };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
}

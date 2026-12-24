mergeInto(LibraryManager.library, {
  PlaytestLab_Download: function (json) {
    var url;
    try {
      var file = new Blob([UTF8ToString(json)], {type: 'application/json'});
      url = URL.createObjectURL(file);
      var link = document.createElement('a');
      link.href = url;
      link.download = 'playtest-export.json';
      link.click();
      return 1;
    } catch (error) {
      return 0;
    } finally {
      if (url) setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
    }
  }
});

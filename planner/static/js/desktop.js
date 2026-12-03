let fullList = document.getElementById('full_list');


new Sortable(fullList, {
    group: 'desktop',
	animation: 200,
	ghostClass: "custom-ghost",
    chosenClass: "custom-chosen",
    dragClass: "custom-drag",
    filter: ".sftp-btn, .material_name, .material_link",
    onEnd: WriteOrder
});

const containers = [
  document.getElementById('cards_container_1'),
  document.getElementById('cards_container_2'),
  document.getElementById('cards_container_3'),
  document.getElementById('cards_container_4')
];

containers.forEach(container => {
  new Sortable(container, {
    group: 'desktop',
	animation: 200,
	ghostClass: "custom-ghost",
    chosenClass: "custom-chosen",
    dragClass: "custom-drag",
    filter: ".sftp-btn, .material_name, .material_link",
    onEnd: WriteOrder
  });
});

const COMPLETED_STATUSES = new Set(['ready', 'otk', 'final']);
let pendingClearListId = null;

function getCompletedCards(container) {
    return Array.from(container.getElementsByClassName('card'))
        .filter(card => COMPLETED_STATUSES.has(card.dataset.taskStatus));
}

function UpdateClearButtons() {
    containers.forEach((container, index) => {
        const button = document.getElementById(`clearBtn_${index + 1}`);
        if (!button) return;
        const hasCompleted = getCompletedCards(container).length > 0;
        button.disabled = !hasCompleted;
        const wrapper = document.getElementById(`clearWrap_${index + 1}`);
        if (wrapper) {
            wrapper.title = hasCompleted
                ? 'Очистить выполненные задачи'
                : 'В списке нет выполненных задач';
        }
    });
}

function AskClearCompleted(button) {
    const listId = button.dataset.listId;
    const container = document.getElementById(`cards_container_${listId}`);
    if (!container) return;

    const cards = getCompletedCards(container);
    if (!cards.length) {
        UpdateClearButtons();
        return;
    }

    const totalDuration = cards.reduce((sum, card) => sum + (parseInt(card.dataset.duration) || 0), 0);
    const nameInput = document.querySelector(`#markerName_${listId} [name="input-markerName"]`);
    const listName = nameInput && nameInput.value.trim() ? nameInput.value.trim() : `Список ${listId}`;

    pendingClearListId = listId;
    document.getElementById('clearCompletedListName').textContent = listName;
    document.getElementById('clearCompletedCount').textContent = cards.length;
    document.getElementById('clearCompletedDuration').textContent = convertFramesToTime(totalDuration);
    bootstrap.Modal.getOrCreateInstance(document.getElementById('clearCompletedModal')).show();
}

function ConfirmClearCompleted() {
    if (!pendingClearListId) return;

    const listId = pendingClearListId;
    const modalElement = document.getElementById('clearCompletedModal');
    const confirmButton = document.getElementById('clearCompletedConfirm');
    confirmButton.disabled = true;

    fetch('clear_completed/', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCookie('csrftoken'),
            'X-Requested-With': 'XMLHttpRequest'
        },
        body: JSON.stringify({ list_id: Number(listId) }),
        credentials: 'same-origin'
    })
    .then(response => response.json().then(data => ({ ok: response.ok, data })))
    .then(({ ok, data }) => {
        if (!ok || data.status !== 'success') {
            throw new Error(data.message || 'Не удалось очистить список');
        }

        bootstrap.Modal.getOrCreateInstance(modalElement).hide();

        if (!data.removed) {
            showToast('В списке нет выполненных задач', 'info');
            UpdateClearButtons();
            return;
        }

        const removedIds = new Set((data.program_ids || []).map(String));
        const container = document.getElementById(`cards_container_${listId}`);
        getCompletedCards(container)
            .filter(card => removedIds.has(card.dataset.programId))
            .forEach(card => card.remove());

        calculateDuration();
        UpdateClearButtons();
        showToast(`Удалено задач: ${data.removed} (${convertFramesToTime(data.duration)})`, 'success');
    })
    .catch(error => {
        console.error('Error:', error);
        showToast(`Ошибка: ${error.message || 'Не удалось очистить список'}`, 'error');
        bootstrap.Modal.getOrCreateInstance(modalElement).hide();
    })
    .finally(() => {
        pendingClearListId = null;
        confirmButton.disabled = false;
    });
}

document.getElementById('clearCompletedModal')?.addEventListener('hidden.bs.modal', () => {
    pendingClearListId = null;
});


function WriteOrder() {
    const orders = containers.map(container => {
        const cards = container.getElementsByClassName('card');
        return Array.from(cards).map(card => card.dataset.programId);
    });
    fetch('update_order/', {
    method: 'POST',
    headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCookie('csrftoken'),
        'X-Requested-With': 'XMLHttpRequest'
    },
    body: JSON.stringify(orders),
    credentials: 'same-origin'
    })
    .then(response => {
        if (!response.ok) {
             console.error(response.status);
        }
        return response.json();
    })
    .then(data => {
        console.log('data', data)
        if (data.status !== 'success') {
            console.error(data.message || 'Unknown server error');
        }
        calculateDuration();
        UpdateClearButtons();

    })
    .catch(error => {
        console.error('Error:', error);
//        revertChanges();
    });
};

function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
};

function FastSearch() {
    let filterVal = filter.value.toLowerCase();
    let fullList = document.getElementById('full_list');
    let cards = fullList.getElementsByClassName('card');
    for (let i = 0; i < cards.length; i++) {
        let materialName = cards[i].getElementsByClassName('material_name')[0];
        if (materialName) {
            let textValue = (materialName.textContent || materialName.innerText).toLowerCase();
            cards[i].style.display = textValue.indexOf(filterVal) > -1 ? '' : 'none';
        }
    }
};

let filter = document.getElementById('list_filter');
filter.addEventListener('keyup', FastSearch);

const input = document.getElementById('list_filter');
const clearBtn = document.getElementById('clear-input');

input.addEventListener('input', function() {
  clearBtn.style.display = this.value.length > 0 ? 'block' : 'none';
});

clearBtn.addEventListener('click', function() {
  input.value = '';
  input.focus();
  clearBtn.style.display = 'none';
  FastSearch();
});

calculateDuration();
UpdateClearButtons();

let currentEditingLabel = null;

function EditListMarker(clickedButton) {
    const newLabel = clickedButton.parentElement;

    // Если уже есть редактируемый элемент - завершаем его редактирование
    if (currentEditingLabel && currentEditingLabel !== newLabel) {
        finishEditing(currentEditingLabel);
    }

    startEditing(newLabel);
}

function startEditing(label) {
    currentEditingLabel = label;
    const markerName = label.querySelector('[name="input-markerName"]');
    const btnEdit = label.querySelector('[name="btn-edit"]');
    const btnApply = label.querySelector('[name="btn-apply"]');

    btnEdit.style.display = 'none';
    btnApply.style.display = '';
    markerName.disabled = false;

    const handleApply = () => finishEditing(label);
    const handleOutsideClick = (e) => {
        if (!label.contains(e.target)) {
            finishEditing(label);
        }
    };
    const handleKeyDown = (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            finishEditing(label);
        }
    };

    btnApply.addEventListener('click', handleApply);
    document.addEventListener('click', handleOutsideClick);
    markerName.addEventListener('keydown', handleKeyDown);

    // Сохраняем ссылки на обработчики для последующего удаления
    label._editHandlers = { handleApply, handleOutsideClick, handleKeyDown };
}

function finishEditing(label) {
    if (!label) return;

    const markerName = label.querySelector('[name="input-markerName"]');
    const btnEdit = label.querySelector('[name="btn-edit"]');
    const btnApply = label.querySelector('[name="btn-apply"]');

    btnEdit.style.display = '';
    btnApply.style.display = 'none';
    markerName.disabled = true;

    // Отправляем изменения на сервер
    WriteMarkerName(markerName);

    // Удаляем обработчики
    if (label._editHandlers) {
        btnApply.removeEventListener('click', label._editHandlers.handleApply);
        document.removeEventListener('click', label._editHandlers.handleOutsideClick);
        markerName.removeEventListener('keydown', label._editHandlers.handleKeyDown);
        delete label._editHandlers;
    }

    if (currentEditingLabel === label) {
        currentEditingLabel = null;
    }
};

function WriteMarkerName(markerName) {
    fetch('update_marker_name/', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCookie('csrftoken'),
            'X-Requested-With': 'XMLHttpRequest'
        },

        body: JSON.stringify([markerName.dataset.listId, markerName.value]),
        credentials: 'same-origin'
        })
        .then(response => {
            if (!response.ok) {
                 console.error(response.status);
            }
            return response.json();
        })
        .then(data => {
            console.log('data', data)
            if (data.status !== 'success') {
                console.error(data.message || 'Unknown server error');
            }

        })
        .catch(error => {
            console.error('Error:', error);
    });
};

function calculateDuration() {
    containers.forEach((container, index) => {
        const cards = container.getElementsByClassName('card');
        const durations = Array.from(cards).map(card => parseInt(card.dataset.duration) || 0);
        const totalDuration = durations.reduce((sum, duration) => sum + duration, 0);

        const containerParent = container.parentNode;
        const resultElement = containerParent.querySelector('.total-duration .total-duration-value');

        // Или создаем новый элемент, если нужно
        // const resultElement = document.createElement('div');
        // resultElement.className = 'total-duration';
        // container.appendChild(resultElement);

        if (resultElement) {
            resultElement.textContent = `Всего: ${convertFramesToTime(totalDuration)}`;
        }
    });
};

function convertFramesToTime(frames, fps = 25) {
    const sec = parseInt(frames) / fps;
    const yy = Math.floor(Math.floor(sec / 3600 / 24) / 365);
    const dd = Math.floor(Math.floor(sec / 3600 / 24) % 365);
    const hh = Math.floor((sec / 3600) % 24);
    const mm = Math.floor((sec % 3600) / 60);
    const ss = Math.floor((sec % 3600) % 60);
    const ff = Math.floor((sec % 1) * fps);

    const formatNum = num => num.toString().padStart(2, '0');

    if (yy < 1) {
        if (dd < 1) {
            return `${formatNum(hh)}:${formatNum(mm)}:${formatNum(ss)}`;
        } else {
            return `${formatNum(dd)}д. ${formatNum(hh)}:${formatNum(mm)}:${formatNum(ss)}`;
        }
    } else {
        if (0 < yy % 10 && yy % 10 < 5) {
            return `${formatNum(yy)}г. ${formatNum(dd)}д. ${formatNum(hh)}:${formatNum(mm)}:${formatNum(ss)}`;
        } else {
            return `${formatNum(yy)}л. ${formatNum(dd)}д. ${formatNum(hh)}:${formatNum(mm)}:${formatNum(ss)}`;
        }
    }
};

function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
};

function copyToSFTP(fileInfo) {
    console.log('copy queue started')
    const fileId = fileInfo.dataset?.fileId || null
    const filePath = fileInfo.dataset?.filePath || null

    if (!fileId && !filePath) {
        console.error('No FileInfo')
        showToast('Ошибка: отсутствует информация о файле', 'error')
        return
    }
    fetch('/file_copy_to_sftp/', {
    method: 'POST',
    headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCookie('csrftoken'),
        'X-Requested-With': 'XMLHttpRequest'
    },
    body: JSON.stringify({
        'file_id': fileId,
        'file_path': filePath
    }),
    credentials: 'same-origin'
    })
    .then(response => response.json())
    .then(data => {
        if (data.status === 'success') {
            console.log('copy success')
                showToast('Начинается загрузка на SFTP...', 'info')
        }
        else {
            console.log('error', data.message)
            showToast(`Ошибка: ${data.message || 'Не удалось загрузить файл'}`, 'error')
        }
    })
    .catch(error => {
        console.error('Error checking poster:', error);
    });
}

function showToast(message, type = 'success') {
    const toastEl = document.getElementById('sftpToast');
    const toast = new bootstrap.Toast(toastEl, {
        delay: 5000,  // автоматически скроется через 3 секунды
        animation: true
    });

    // Устанавливаем цвет фона в зависимости от типа
    const colors = {
        success: 'bg-success-subtle text-success-subtle border-success-subtle',
        error: 'bg-danger-subtle text-danger-subtle border danger-subtle',
        warning: 'bg-warning-subtle text-warning-emphasis border-warning-subtle',
        info: 'bg-info-subtle text-info-subtle border-info-subtle'
    };

    // Очищаем предыдущие классы и добавляем новые
    toastEl.className = `toast align-items-center border ${colors[type] || colors.success}`;

    // Устанавливаем сообщение
    toastEl.querySelector('.toast-body').textContent = message;

    // Показываем toast
    toast.show();
}